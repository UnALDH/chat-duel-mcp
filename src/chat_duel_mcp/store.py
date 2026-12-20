"""SQLite WAL state store, atomic turn-taking, heterogeneous model telemetry, i18n transcripts, and live overview snapshots."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .i18n import (
    AVAILABLE_LOCALES,
    format_labeled_enum,
    format_round_label,
    get_ui_strings,
    normalize_locale,
    resolve_locale,
)

DEFAULT_DATA_DIR = Path.home() / ".chat-duel-mcp"
DEFAULT_MAX_ROUNDS = 4
MIN_WAIT_SECONDS = 1
MAX_WAIT_SECONDS = 45
DEFAULT_WAIT_SECONDS = 25
THINKING_WAIT_SECONDS = 40
POLL_INTERVAL_SECONDS = 0.25
HEARTBEAT_INTERVAL_SECONDS = 5.0
STALE_UNREAD_SECONDS = 90.0
STALE_THINKING_SECONDS = 300.0
OVERVIEW_MAX_PAYLOAD_BYTES = 700_000

VALID_STANCE_TAGS = ("opening", "rebuttal", "proposal", "concession", "final")
VALID_OUTCOMES = ("consensus", "conceded", "deadlock", "max_rounds")

_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

_TRANSCRIPT_WRITE_LOCK = threading.Lock()
_LOCK_RETRY_SECONDS = 0.02
_LOCK_TIMEOUT_SECONDS = 15.0


class RoomNotFoundError(ValueError):
    """Raised when a requested duel room does not exist."""


def _row_get(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    return row[key] if key in row.keys() else default


def _tail_utf8_bytes(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    if max_bytes <= 0:
        return ""
    sliced = raw[-max_bytes:]
    # Trim leading UTF-8 continuation bytes so we never split a multibyte character.
    idx = 0
    while idx < len(sliced) and (sliced[idx] & 0xC0) == 0x80:
        idx += 1
    trimmed = sliced[idx:].decode("utf-8", errors="ignore")
    nl = trimmed.find("\n")
    if nl != -1 and nl < len(trimmed) // 2:
        trimmed = trimmed[nl + 1 :]
    return trimmed


@contextlib.contextmanager
def _cross_process_lock(lock_path: Path, timeout: float = _LOCK_TIMEOUT_SECONDS) -> Iterator[None]:
    """Zero-dependency cross-platform advisory file lock (msvcrt on Windows, fcntl on POSIX)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with open(lock_path, "a+b") as fh:
        fd = fh.fileno()
        if os.name == "nt":
            import msvcrt

            try:
                if os.fstat(fd).st_size == 0:
                    fh.write(b"\0")
                    fh.flush()
            except OSError:
                pass
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out acquiring lock: {lock_path}")
                    time.sleep(_LOCK_RETRY_SECONDS)
            try:
                yield
            finally:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out acquiring lock: {lock_path}")
                    time.sleep(_LOCK_RETRY_SECONDS)
            try:
                yield
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_utc_iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        cleaned = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
        return datetime.fromisoformat(cleaned).timestamp()
    except ValueError:
        return None


def resolve_default_db_path(db_path: str | Path | None = None) -> Path:
    env_db = os.environ.get("CHAT_DUEL_DB")
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    if env_db:
        return Path(env_db).expanduser().resolve()
    return (DEFAULT_DATA_DIR / "duels.db").resolve()


def resolve_default_transcripts_dir(db_path: Path, transcripts_dir: str | Path | None = None) -> Path:
    env_transcripts = os.environ.get("CHAT_DUEL_TRANSCRIPTS_DIR")
    if transcripts_dir is not None:
        return Path(transcripts_dir).expanduser().resolve()
    if env_transcripts:
        return Path(env_transcripts).expanduser().resolve()
    return (db_path.parent / "transcripts").resolve()


def normalize_room_id(room_id: str) -> str:
    if not isinstance(room_id, str):
        raise ValueError("room_id must be a string.")
    raw = room_id.strip()
    if not raw:
        raise ValueError("room_id must not be empty.")
    if ".." in raw:
        raise ValueError("room_id must not contain '..'.")

    cleaned = re.sub(r"[^\w.-]+", "-", raw, flags=re.UNICODE)
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    cleaned = cleaned.strip(".-")
    if not cleaned or not any(ch.isalnum() for ch in cleaned):
        raise ValueError("room_id must contain at least one letter or digit.")
    if ".." in cleaned:
        raise ValueError("room_id must not contain '..'.")
    cleaned = cleaned[:64].rstrip(".-")
    if not cleaned or not any(ch.isalnum() for ch in cleaned):
        raise ValueError("room_id must contain at least one letter or digit.")
    return cleaned


def normalize_participant_name(name: str) -> str:
    if not isinstance(name, str):
        raise ValueError("participant_id must be a string.")
    raw = name.strip()
    if not raw:
        return ""
    cleaned = re.sub(r"[^\w.-]+", "-", raw, flags=re.UNICODE)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip(".-")
    return cleaned[:48].rstrip(".-")


def _safe_filename_stem(room_id: str) -> str:
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", room_id).strip(".-") or "room"
    base_name = stem.split(".", 1)[0].upper()
    if base_name in _WINDOWS_RESERVED_NAMES:
        stem = f"room-{stem}"
    return stem


def _normalize_points(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        return [stripped] if stripped else []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    raise ValueError("Points list must be a string or list of strings.")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _allocate_transcript_path(transcripts_dir: Path, room_id: str, suffix: str = "") -> Path:
    transcripts_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = _safe_filename_stem(room_id)
    tag = f"_{suffix}" if suffix else ""
    base = f"{stamp}_{stem}{tag}"
    candidate = transcripts_dir / f"{base}.md"
    idx = 2
    while candidate.exists():
        candidate = transcripts_dir / f"{base}-{idx}.md"
        idx += 1
    return candidate


def _sample_room_texts(
    room: dict[str, Any],
    participants: list[dict[str, Any]],
    messages: list[dict[str, Any]],
) -> list[str]:
    samples: list[str] = [str(room.get("topic") or ""), str(room.get("verdict") or "")]
    for p in participants:
        if p.get("stance"):
            samples.append(str(p["stance"]))
    for m in messages[:6]:
        if m.get("content"):
            samples.append(str(m["content"]))
    return samples


def _compute_avg_turn_seconds_by_sender(messages: list[dict[str, Any]]) -> dict[str, float]:
    deltas: dict[str, list[float]] = {}
    for idx in range(1, len(messages)):
        prev_msg = messages[idx - 1]
        cur_msg = messages[idx]
        if prev_msg["sender"] == cur_msg["sender"]:
            continue
        t_prev = parse_utc_iso(prev_msg.get("created_at"))
        t_cur = parse_utc_iso(cur_msg.get("created_at"))
        if t_prev is not None and t_cur is not None and t_cur >= t_prev:
            deltas.setdefault(cur_msg["sender"], []).append(t_cur - t_prev)
    return {sender: round(sum(vals) / len(vals), 1) for sender, vals in deltas.items() if vals}


def _render_transcript_markdown(
    room: dict[str, Any],
    participants: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    addenda: list[dict[str, Any]] | None = None,
    locale: str | None = None,
) -> str:
    resolved = resolve_locale(
        explicit_locale=locale,
        room_locale=room.get("locale"),
        sample_texts=_sample_room_texts(room, participants, messages),
    )
    t = get_ui_strings(resolved)

    lines: list[str] = [
        f"# {t['transcript_title']} — `{room['room_id']}`",
        "",
        f"- **{t['topic']}:** {room.get('topic') or t['unspecified']}",
        f"- **{t['status']}:** {format_labeled_enum(resolved, 'status', room.get('status'))}",
        f"- **{t['outcome']}:** {format_labeled_enum(resolved, 'outcome', room.get('outcome'))}",
        f"- **{t['max_rounds']}:** {room.get('max_rounds')}",
        f"- **{t['created']}:** {room.get('created_at')}",
        f"- **{t['updated']}:** {room.get('updated_at')}",
        "",
        f"## {t['participants']}",
        "",
    ]
    for p in participants:
        tags = [x for x in (p.get("client_label"), p.get("model_label")) if x]
        meta = f" ({' · '.join(tags)})" if tags else ""
        stance = f" — {p['stance']}" if p.get("stance") else ""
        lines.append(f"- **`{p['participant_id']}`**{meta}{stance}")

    if room.get("verdict"):
        lines.extend(
            [
                "",
                f"## {t['final_verdict']}",
                "",
                f"> {t['concluded_by']} `{room.get('concluded_by')}` ({format_labeled_enum(resolved, 'outcome', room.get('outcome'))})",
                "",
                room["verdict"],
            ]
        )

    if addenda:
        lines.extend(["", f"## {t['peer_addendum']}", ""])
        for item in addenda:
            outcome_fmt = format_labeled_enum(resolved, "outcome", item.get("outcome"))
            lines.append(
                f"### `{item.get('participant_id', 'peer')}` ({outcome_fmt}) · *{item.get('recorded_at', '')}*"
            )
            lines.append("")
            lines.append(item.get("verdict", ""))
            lines.append("")

    lines.extend(["", f"## {t['debate_log']}", ""])
    for msg in messages:
        round_lbl = format_round_label(resolved, int(msg["round"]))
        stance_lbl = format_labeled_enum(resolved, "stance", msg.get("stance_tag"))
        lines.append(f"### #{msg['seq']} · {round_lbl} · `{msg['sender']}` ({stance_lbl})")
        lines.append(f"*{msg['created_at']}*")
        lines.append("")
        lines.append(msg["content"])
        if msg.get("agreements"):
            lines.append("")
            lines.append(f"**{t['accepted_points']}:**")
            for item in msg["agreements"]:
                lines.append(f"- {item}")
        if msg.get("objections"):
            lines.append("")
            lines.append(f"**{t['unresolved_objections']}:**")
            for item in msg["objections"]:
                lines.append(f"- {item}")
        lines.append("")

    return "\n".join(lines)


class DuelStore:
    """Concurrency-safe SQLite WAL store shared across independent MCP server processes."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        transcripts_dir: str | Path | None = None,
        *,
        readonly: bool = False,
    ) -> None:
        self.db_path = resolve_default_db_path(db_path)
        self.transcripts_dir = resolve_default_transcripts_dir(self.db_path, transcripts_dir)
        self.readonly = bool(readonly)
        if not self.readonly:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.transcripts_dir.mkdir(parents=True, exist_ok=True)
            self._init_schema()

    def _connect(self, *, readonly: bool = False) -> sqlite3.Connection:
        if readonly:
            uri = f"{self.db_path.as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=15.0, isolation_level=None)
        else:
            conn = sqlite3.connect(str(self.db_path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000;")
        if not readonly:
            conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        init_lock = self.db_path.with_suffix(".init.lock")
        deadline = time.monotonic() + 10.0
        with _cross_process_lock(init_lock):
            while True:
                conn = self._connect()
                try:
                    mode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
                    if mode != "wal":
                        conn.execute("PRAGMA journal_mode = WAL;")
                    conn.execute("PRAGMA synchronous = NORMAL;")
                    conn.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS rooms (
                            room_id TEXT PRIMARY KEY,
                            topic TEXT NOT NULL DEFAULT '',
                            status TEXT NOT NULL DEFAULT 'open',
                            max_rounds INTEGER NOT NULL DEFAULT 4,
                            created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL,
                            concluded_by TEXT,
                            outcome TEXT,
                            verdict TEXT,
                            transcript_path TEXT,
                            addenda_json TEXT NOT NULL DEFAULT '[]',
                            locale TEXT NOT NULL DEFAULT '',
                            revision INTEGER NOT NULL DEFAULT 0
                        );

                        CREATE TABLE IF NOT EXISTS participants (
                            room_id TEXT NOT NULL,
                            participant_id TEXT NOT NULL,
                            client_label TEXT NOT NULL DEFAULT '',
                            model_label TEXT NOT NULL DEFAULT '',
                            stance TEXT NOT NULL DEFAULT '',
                            joined_at TEXT NOT NULL,
                            last_seen_at TEXT NOT NULL,
                            last_read_seq INTEGER NOT NULL DEFAULT 0,
                            PRIMARY KEY (room_id, participant_id),
                            FOREIGN KEY (room_id) REFERENCES rooms(room_id) ON DELETE CASCADE
                        );

                        CREATE TABLE IF NOT EXISTS messages (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            room_id TEXT NOT NULL,
                            seq INTEGER NOT NULL,
                            sender TEXT NOT NULL,
                            round_num INTEGER NOT NULL,
                            stance_tag TEXT NOT NULL DEFAULT 'rebuttal',
                            content TEXT NOT NULL,
                            agreements_json TEXT NOT NULL DEFAULT '[]',
                            objections_json TEXT NOT NULL DEFAULT '[]',
                            created_at TEXT NOT NULL,
                            UNIQUE(room_id, seq),
                            FOREIGN KEY (room_id) REFERENCES rooms(room_id) ON DELETE CASCADE
                        );

                        CREATE INDEX IF NOT EXISTS idx_messages_room_seq ON messages(room_id, seq);
                        """
                    )
                    # Idempotent schema migrations for pre-v1.1, v1.1, and v1.2 databases.
                    room_cols = {row["name"] for row in conn.execute("PRAGMA table_info(rooms)").fetchall()}
                    if "addenda_json" not in room_cols:
                        conn.execute("ALTER TABLE rooms ADD COLUMN addenda_json TEXT NOT NULL DEFAULT '[]'")
                    if "locale" not in room_cols:
                        conn.execute("ALTER TABLE rooms ADD COLUMN locale TEXT NOT NULL DEFAULT ''")
                    if "revision" not in room_cols:
                        conn.execute("ALTER TABLE rooms ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")

                    part_cols = {row["name"] for row in conn.execute("PRAGMA table_info(participants)").fetchall()}
                    if "model_label" not in part_cols:
                        conn.execute("ALTER TABLE participants ADD COLUMN model_label TEXT NOT NULL DEFAULT ''")
                    return
                except sqlite3.OperationalError as exc:
                    if ("locked" in str(exc).lower() or "busy" in str(exc).lower()) and time.monotonic() < deadline:
                        time.sleep(0.05)
                        continue
                    raise
                finally:
                    conn.close()

    def join_room(
        self,
        room_id: str,
        participant_id: str | None = None,
        topic: str = "",
        stance: str = "",
        client_label: str = "",
        model_label: str = "",
        locale: str = "",
        max_rounds: int | None = None,
        reset: bool = False,
        rejoin: bool = False,
    ) -> dict[str, Any]:
        norm_room = normalize_room_id(room_id)
        norm_locale = normalize_locale(locale) or ""
        clean_model = model_label.strip()[:64]
        clean_client = client_label.strip()[:48]
        rounds = DEFAULT_MAX_ROUNDS if max_rounds is None else max(1, min(int(max_rounds), 20))
        now = utc_now_iso()
        archive_snapshot: tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]] | None = None

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()

            if existing is not None and reset:
                old_msgs = self._fetch_messages(conn, norm_room)
                if old_msgs:
                    old_participants = self._fetch_participants(conn, norm_room)
                    old_addenda = json.loads(existing["addenda_json"] or "[]")
                    old_path = existing["transcript_path"]
                    if not old_path or not Path(old_path).exists() or existing["status"] != "concluded":
                        archive_snapshot = (dict(existing), old_participants, old_msgs, old_addenda)
                conn.execute("DELETE FROM rooms WHERE room_id = ?", (norm_room,))
                existing = None

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO rooms (room_id, topic, status, max_rounds, created_at, updated_at, addenda_json, locale)
                    VALUES (?, ?, 'open', ?, ?, ?, '[]', ?)
                    """,
                    (norm_room, topic.strip(), rounds, now, now, norm_locale),
                )
                room_row = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
                created_new = True
            else:
                created_new = False
                if topic.strip() and not existing["topic"]:
                    conn.execute(
                        "UPDATE rooms SET topic = ?, updated_at = ?, revision = revision + 1 WHERE room_id = ?",
                        (topic.strip(), now, norm_room),
                    )
                if norm_locale and not existing["locale"]:
                    conn.execute(
                        "UPDATE rooms SET locale = ?, updated_at = ?, revision = revision + 1 WHERE room_id = ?",
                        (norm_locale, now, norm_room),
                    )
                room_row = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()

            existing_participants = self._fetch_participants(conn, norm_room)
            existing_ids = {p["participant_id"] for p in existing_participants}

            requested = normalize_participant_name(participant_id or "")
            if not requested or requested.lower() == "auto":
                prefix = normalize_participant_name(clean_client) or "side"
                idx = 1
                while True:
                    suffix = chr(ord("a") + idx - 1) if idx <= 26 else str(idx)
                    candidate = f"{prefix}-{suffix}"
                    if candidate not in existing_ids:
                        assigned_id = candidate
                        break
                    idx += 1
            elif requested in existing_ids and not rejoin:
                idx = 2
                while f"{requested}-{idx}" in existing_ids:
                    idx += 1
                assigned_id = f"{requested}-{idx}"
            else:
                assigned_id = requested

            messages = self._fetch_messages(conn, norm_room)
            max_existing_seq = messages[-1]["seq"] if messages else 0

            if assigned_id in existing_ids:
                conn.execute(
                    """
                    UPDATE participants
                    SET stance = CASE WHEN ? != '' THEN ? ELSE stance END,
                        client_label = CASE WHEN ? != '' THEN ? ELSE client_label END,
                        model_label = CASE WHEN ? != '' THEN ? ELSE model_label END,
                        last_seen_at = ?,
                        last_read_seq = MAX(last_read_seq, ?)
                    WHERE room_id = ? AND participant_id = ?
                    """,
                    (
                        stance.strip(),
                        stance.strip(),
                        clean_client,
                        clean_client,
                        clean_model,
                        clean_model,
                        now,
                        max_existing_seq,
                        norm_room,
                        assigned_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO participants (room_id, participant_id, client_label, model_label, stance, joined_at, last_seen_at, last_read_seq)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (norm_room, assigned_id, clean_client, clean_model, stance.strip(), now, now, max_existing_seq),
                )

            participants = self._fetch_participants(conn, norm_room)

            if room_row["status"] == "open" and len(participants) >= 2:
                conn.execute(
                    "UPDATE rooms SET status = 'active', updated_at = ?, revision = revision + 1 WHERE room_id = ?",
                    (now, norm_room),
                )
                room_row = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()

            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        archived_previous_transcript: str | None = None
        if archive_snapshot is not None:
            old_room, old_participants, old_msgs, old_addenda = archive_snapshot
            archive_path = _allocate_transcript_path(self.transcripts_dir, norm_room, suffix="archived")
            _atomic_write_text(
                archive_path,
                _render_transcript_markdown(old_room, old_participants, old_msgs, old_addenda),
            )
            archived_previous_transcript = str(archive_path)

        is_concluded = room_row["status"] == "concluded"
        if is_concluded:
            next_action = (
                f"Room '{norm_room}' is already concluded ({room_row['outcome']}). "
                "Call join_duel with reset=true to start a fresh duel in this room, or pick a new room_id."
            )
        elif messages:
            next_action = (
                f"You joined as '{assigned_id}' (cursor synced to #{max_existing_seq}). "
                f"There are already {len(messages)} message(s) in the room. "
                "Read them carefully and call send_and_wait with your response, or wait_for_peer if you already spoke last."
            )
        elif len(participants) == 1:
            next_action = (
                f"You are the first participant ('{assigned_id}'). "
                "Optionally call duel_overview(room_id=...) once to open the live side overview panel, then call send_and_wait (opening) or wait_for_peer."
            )
        else:
            next_action = (
                f"You joined as '{assigned_id}' alongside {[p['participant_id'] for p in participants if p['participant_id'] != assigned_id]}. "
                "If the peer hasn't spoken yet and you should respond second, call wait_for_peer; otherwise call send_and_wait."
            )

        payload: dict[str, Any] = {
            "room_id": norm_room,
            "created_new_room": created_new,
            "assigned_participant_id": assigned_id,
            "room_status": room_row["status"],
            "topic": room_row["topic"],
            "locale": room_row["locale"],
            "max_rounds": room_row["max_rounds"],
            "participants": participants,
            "existing_messages": messages,
            "verdict": room_row["verdict"],
            "outcome": room_row["outcome"],
            "addenda": json.loads(room_row["addenda_json"] or "[]"),
            "transcript_path": room_row["transcript_path"],
            "next_action": next_action,
        }
        if archived_previous_transcript is not None:
            payload["archived_previous_transcript"] = archived_previous_transcript
        return payload

    def send_and_wait(
        self,
        room_id: str,
        participant_id: str,
        message: str,
        stance_tag: str = "rebuttal",
        agreements: list[str] | str | None = None,
        objections: list[str] | str | None = None,
        wait_seconds: int = DEFAULT_WAIT_SECONDS,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        norm_room = normalize_room_id(room_id)
        norm_sender = normalize_participant_name(participant_id)
        body = (message or "").strip()
        if not norm_sender:
            raise ValueError("participant_id is required (use assigned_participant_id returned by join_duel).")
        if not body:
            raise ValueError("message must not be empty.")

        tag = stance_tag.strip().lower() if stance_tag else "rebuttal"
        if tag not in VALID_STANCE_TAGS:
            tag = "rebuttal"

        agree_list = _normalize_points(agreements)
        object_list = _normalize_points(objections)
        now = utc_now_iso()

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
            if room is None:
                raise RoomNotFoundError(f"Room '{norm_room}' does not exist. Call join_duel first.")

            participant = conn.execute(
                "SELECT * FROM participants WHERE room_id = ? AND participant_id = ?",
                (norm_room, norm_sender),
            ).fetchone()
            if participant is None:
                raise ValueError(
                    f"Participant '{norm_sender}' has not joined room '{norm_room}'. Call join_duel first."
                )

            if room["status"] == "concluded":
                all_msgs = self._fetch_messages(conn, norm_room)
                conn.execute("COMMIT")
                return self._concluded_payload(room, norm_sender, all_msgs)

            prev_cursor = int(participant["last_read_seq"])
            unread_before_send = self._fetch_unread_peer_messages(conn, norm_room, norm_sender, prev_cursor)
            max_rounds = int(room["max_rounds"])

            sender_counts = self._fetch_sender_counts(conn, norm_room)
            participant_ids = [
                r["participant_id"]
                for r in conn.execute("SELECT participant_id FROM participants WHERE room_id = ?", (norm_room,)).fetchall()
            ]
            sender_turn = sender_counts.get(norm_sender, 0) + 1

            if sender_turn > max_rounds:
                if unread_before_send:
                    latest_unread = max(m["seq"] for m in unread_before_send)
                    conn.execute(
                        "UPDATE participants SET last_read_seq = MAX(last_read_seq, ?), last_seen_at = ? "
                        "WHERE room_id = ? AND participant_id = ?",
                        (latest_unread, now, norm_room, norm_sender),
                    )
                else:
                    conn.execute(
                        "UPDATE participants SET last_seen_at = ? WHERE room_id = ? AND participant_id = ?",
                        (now, norm_room, norm_sender),
                    )
                all_reached = self._all_participants_reached_limit(participant_ids, sender_counts, max_rounds)
                conn.execute("COMMIT")
                return {
                    "status": "ROUND_LIMIT_REACHED",
                    "room_id": norm_room,
                    "participant_id": norm_sender,
                    "rejected_over_limit": True,
                    "round": max_rounds,
                    "max_rounds": max_rounds,
                    "your_turns_used": sender_counts.get(norm_sender, 0),
                    "your_turns_remaining": 0,
                    "round_limit_reached": True,
                    "all_participants_finished": all_reached,
                    "new_messages": unread_before_send,
                    "next_action": (
                        f"You have already used all {max_rounds}/{max_rounds} of your allowed turns; this extra message was not posted. "
                        + (
                            "All participants have finished their final round—call conclude_duel now."
                            if all_reached
                            else "Your peer has not yet posted their final closing turn—call wait_for_peer to receive it, or call conclude_duel if you are ready to end."
                        )
                    ),
                }

            last_seq_row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM messages WHERE room_id = ?",
                (norm_room,),
            ).fetchone()
            new_seq = int(last_seq_row["max_seq"]) + 1
            round_num = sender_turn

            conn.execute(
                """
                INSERT INTO messages (room_id, seq, sender, round_num, stance_tag, content, agreements_json, objections_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    norm_room,
                    new_seq,
                    norm_sender,
                    round_num,
                    tag,
                    body,
                    json.dumps(agree_list, ensure_ascii=False),
                    json.dumps(object_list, ensure_ascii=False),
                    now,
                ),
            )
            conn.execute(
                "UPDATE participants SET last_read_seq = ?, last_seen_at = ? WHERE room_id = ? AND participant_id = ?",
                (new_seq, now, norm_room, norm_sender),
            )
            conn.execute(
                "UPDATE rooms SET updated_at = ?, revision = revision + 1, "
                "status = CASE WHEN status = 'open' THEN 'active' ELSE status END WHERE room_id = ?",
                (now, norm_room),
            )

            sender_counts[norm_sender] = sender_turn
            all_reached = self._all_participants_reached_limit(participant_ids, sender_counts, max_rounds)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        sent_meta = {
            "seq": new_seq,
            "round": round_num,
            "max_rounds": max_rounds,
            "stance_tag": tag,
        }

        if unread_before_send:
            my_remaining = max(0, max_rounds - sender_turn)
            return {
                "status": "ROUND_LIMIT_REACHED" if all_reached else "PEER_REPLIED",
                "room_id": norm_room,
                "participant_id": norm_sender,
                "sent": sent_meta,
                "round": round_num,
                "max_rounds": max_rounds,
                "your_turns_used": sender_turn,
                "your_turns_remaining": my_remaining,
                "round_limit_reached": all_reached,
                "new_messages": unread_before_send,
                "next_action": self._reply_guidance(sender_turn, max_rounds, all_reached),
            }

        if all_reached:
            return {
                "status": "ROUND_LIMIT_REACHED",
                "room_id": norm_room,
                "participant_id": norm_sender,
                "sent": sent_meta,
                "round": round_num,
                "max_rounds": max_rounds,
                "your_turns_used": sender_turn,
                "your_turns_remaining": 0,
                "round_limit_reached": True,
                "new_messages": [],
                "next_action": (
                    f"All participants have completed the final round ({round_num}/{max_rounds}). "
                    "Call conclude_duel now with an honest outcome ('consensus', 'conceded', or 'deadlock') and a clear final verdict."
                ),
            }

        wait_result = self.wait_for_peer(
            norm_room,
            norm_sender,
            wait_seconds=wait_seconds,
            cancel_event=cancel_event,
        )
        wait_result["sent"] = sent_meta
        return wait_result

    def wait_for_peer(
        self,
        room_id: str,
        participant_id: str,
        wait_seconds: int = DEFAULT_WAIT_SECONDS,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        norm_room = normalize_room_id(room_id)
        norm_me = normalize_participant_name(participant_id)
        if not norm_me:
            raise ValueError("participant_id is required.")

        clamped_wait = max(MIN_WAIT_SECONDS, min(int(wait_seconds), MAX_WAIT_SECONDS))
        deadline = time.monotonic() + clamped_wait
        last_heartbeat = time.monotonic()

        ro_conn = self._connect(readonly=True)
        try:
            self._touch_heartbeat(norm_room, norm_me)
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return {
                        "status": "CANCELLED",
                        "room_id": norm_room,
                        "participant_id": norm_me,
                        "new_messages": [],
                    }

                has_event = self._check_ro_wakeup(ro_conn, norm_room, norm_me)
                if has_event:
                    result = self._claim_unread_or_concluded(norm_room, norm_me)
                    if result is not None:
                        return result

                now_mono = time.monotonic()
                if now_mono - last_heartbeat >= HEARTBEAT_INTERVAL_SECONDS:
                    self._touch_heartbeat(norm_room, norm_me)
                    last_heartbeat = now_mono

                remaining = deadline - now_mono
                if remaining <= 0:
                    break

                sleep_for = min(POLL_INTERVAL_SECONDS, remaining)
                if cancel_event is not None:
                    if cancel_event.wait(sleep_for):
                        return {
                            "status": "CANCELLED",
                            "room_id": norm_room,
                            "participant_id": norm_me,
                            "new_messages": [],
                        }
                else:
                    time.sleep(sleep_for)
        finally:
            ro_conn.close()

        telemetry = self._compute_waiting_telemetry(norm_room, norm_me)
        return {
            "status": "PEER_THINKING",
            "room_id": norm_room,
            "participant_id": norm_me,
            "waited_seconds": clamped_wait,
            "round": telemetry["current_round"],
            "max_rounds": telemetry["max_rounds"],
            "peers": telemetry["peers"],
            "peer_state": telemetry["peer_state"],
            "peer_detail_state": telemetry["peer_detail_state"],
            "seconds_waiting_for_reply": telemetry["seconds_waiting_for_reply"],
            "peer_avg_turn_seconds": telemetry["peer_avg_turn_seconds"],
            "recommended_wait_seconds": telemetry["recommended_wait_seconds"],
            "new_messages": [],
            "next_action": telemetry["next_action"],
        }

    def _compute_waiting_telemetry(self, norm_room: str, norm_me: str) -> dict[str, Any]:
        snapshot = self.get_status(norm_room, include_messages=True)
        messages: list[dict[str, Any]] = snapshot["messages"]
        participants: list[dict[str, Any]] = snapshot["participants"]
        me = next((p for p in participants if p["participant_id"] == norm_me), None)
        peers = [p for p in participants if p["participant_id"] != norm_me]

        my_msgs = [m for m in messages if m["sender"] == norm_me]
        my_latest_seq = my_msgs[-1]["seq"] if my_msgs else 0
        now_ts = time.time()

        if my_msgs:
            ref_ts = parse_utc_iso(my_msgs[-1].get("created_at"))
        elif me is not None:
            ref_ts = parse_utc_iso(me.get("joined_at"))
        else:
            ref_ts = None
        seconds_waiting = round(max(0.0, now_ts - ref_ts), 1) if ref_ts is not None else 0.0

        avg_by_sender = _compute_avg_turn_seconds_by_sender(messages)
        peer_avgs = [avg_by_sender[p["participant_id"]] for p in peers if p["participant_id"] in avg_by_sender]
        peer_avg_turn = round(sum(peer_avgs) / len(peer_avgs), 1) if peer_avgs else None

        if not peers:
            detail_state = "not_joined"
            peer_state = "stale" if seconds_waiting >= STALE_UNREAD_SECONDS else "not_joined"
        elif my_latest_seq == 0:
            # Waiting for peer's opening statement after they joined.
            detail_state = "thinking"
            peer_state = "stale" if seconds_waiting >= STALE_THINKING_SECONDS else "thinking"
        elif any(int(p.get("last_read_seq") or 0) >= my_latest_seq for p in peers):
            detail_state = "thinking"
            peer_state = "stale" if seconds_waiting >= STALE_THINKING_SECONDS else "thinking"
        else:
            detail_state = "unread"
            peer_state = "stale" if seconds_waiting >= STALE_UNREAD_SECONDS else "unread"

        if peer_state == "thinking":
            recommended_wait = THINKING_WAIT_SECONDS
            next_action = (
                f"Your peer has already read your message and is actively reasoning (waiting {int(seconds_waiting)}s). "
                f"Call wait_for_peer again with wait_seconds={recommended_wait} (up to ~12 retries for deep-thinking models)."
            )
        elif peer_state == "stale":
            recommended_wait = DEFAULT_WAIT_SECONDS
            reason_hint = (
                "the peer has not joined or has not fetched your message yet (may be paused or waiting for tool approval)"
                if detail_state in ("not_joined", "unread")
                else "the peer has been thinking for over 5 minutes"
            )
            next_action = (
                f"WARNING: Peer looks stalled (waiting {int(seconds_waiting)}s; {reason_hint}). "
                "Notify the user to check the other session window rather than looping indefinitely."
            )
        elif peer_state == "unread":
            recommended_wait = DEFAULT_WAIT_SECONDS
            next_action = (
                f"Peer has joined but has not fetched your latest message yet (waiting {int(seconds_waiting)}s). "
                f"Call wait_for_peer again (wait_seconds={recommended_wait}); if still unread past 90s, warn the user."
            )
        else:
            recommended_wait = DEFAULT_WAIT_SECONDS
            next_action = (
                f"No peer has joined room '{norm_room}' yet (waiting {int(seconds_waiting)}s). "
                f"Call wait_for_peer again (wait_seconds={recommended_wait}); if still unjoined past 90s, notify the user."
            )

        return {
            "current_round": snapshot["current_round"],
            "max_rounds": snapshot["max_rounds"],
            "peers": peers,
            "peer_state": peer_state,
            "peer_detail_state": detail_state,
            "seconds_waiting_for_reply": seconds_waiting,
            "peer_avg_turn_seconds": peer_avg_turn,
            "recommended_wait_seconds": recommended_wait,
            "next_action": next_action,
        }

    def _check_ro_wakeup(self, ro_conn: sqlite3.Connection, norm_room: str, norm_me: str) -> bool:
        room = ro_conn.execute("SELECT status FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
        if room is None:
            raise ValueError(f"Room '{norm_room}' does not exist. Call join_duel first.")
        participant = ro_conn.execute(
            "SELECT last_read_seq FROM participants WHERE room_id = ? AND participant_id = ?",
            (norm_room, norm_me),
        ).fetchone()
        if participant is None:
            raise ValueError(f"Participant '{norm_me}' has not joined room '{norm_room}'.")

        if room["status"] == "concluded":
            return True

        cursor = int(participant["last_read_seq"])
        unread = ro_conn.execute(
            "SELECT 1 FROM messages WHERE room_id = ? AND seq > ? AND sender != ? LIMIT 1",
            (norm_room, cursor, norm_me),
        ).fetchone()
        return unread is not None

    def _touch_heartbeat(self, norm_room: str, norm_me: str) -> None:
        now = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            room = conn.execute("SELECT 1 FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
            if room is None:
                raise RoomNotFoundError(f"Room '{norm_room}' does not exist. Call join_duel first.")
            cur = conn.execute(
                "UPDATE participants SET last_seen_at = ? WHERE room_id = ? AND participant_id = ?",
                (now, norm_room, norm_me),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Participant '{norm_me}' has not joined room '{norm_room}'.")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _claim_unread_or_concluded(self, norm_room: str, norm_me: str) -> dict[str, Any] | None:
        now = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
            if room is None:
                raise RoomNotFoundError(f"Room '{norm_room}' does not exist. Call join_duel first.")

            participant = conn.execute(
                "SELECT * FROM participants WHERE room_id = ? AND participant_id = ?",
                (norm_room, norm_me),
            ).fetchone()
            if participant is None:
                raise ValueError(f"Participant '{norm_me}' has not joined room '{norm_room}'.")

            conn.execute(
                "UPDATE participants SET last_seen_at = ? WHERE room_id = ? AND participant_id = ?",
                (now, norm_room, norm_me),
            )

            cursor = int(participant["last_read_seq"])
            unread = self._fetch_unread_peer_messages(conn, norm_room, norm_me, cursor)
            if unread:
                latest_seq = max(m["seq"] for m in unread)
                conn.execute(
                    "UPDATE participants SET last_read_seq = MAX(last_read_seq, ?) WHERE room_id = ? AND participant_id = ?",
                    (latest_seq, norm_room, norm_me),
                )

            if room["status"] == "concluded":
                all_msgs = self._fetch_messages(conn, norm_room)
                conn.execute("COMMIT")
                payload = self._concluded_payload(room, norm_me, all_msgs)
                payload["new_messages"] = unread
                return payload

            if unread:
                participant_ids = [
                    r["participant_id"]
                    for r in conn.execute("SELECT participant_id FROM participants WHERE room_id = ?", (norm_room,)).fetchall()
                ]
                sender_counts = self._fetch_sender_counts(conn, norm_room)
                max_rounds = int(room["max_rounds"])
                my_turns = sender_counts.get(norm_me, 0)
                current_round = max(sender_counts.values(), default=1)
                limit_hit = self._all_participants_reached_limit(participant_ids, sender_counts, max_rounds)
                conn.execute("COMMIT")
                return {
                    "status": "ROUND_LIMIT_REACHED" if limit_hit else "PEER_REPLIED",
                    "room_id": norm_room,
                    "participant_id": norm_me,
                    "round": current_round,
                    "max_rounds": max_rounds,
                    "your_turns_used": my_turns,
                    "your_turns_remaining": max(0, max_rounds - my_turns),
                    "round_limit_reached": limit_hit,
                    "new_messages": unread,
                    "next_action": self._reply_guidance(my_turns, max_rounds, limit_hit),
                }

            conn.execute("COMMIT")
            return None
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def conclude_room(
        self,
        room_id: str,
        participant_id: str,
        outcome: str,
        verdict: str,
    ) -> dict[str, Any]:
        norm_room = normalize_room_id(room_id)
        norm_me = normalize_participant_name(participant_id)
        if not norm_me:
            raise ValueError("participant_id is required (use assigned_participant_id returned by join_duel).")

        norm_outcome = (outcome or "").strip().lower()
        if norm_outcome not in VALID_OUTCOMES:
            raise ValueError(f"outcome must be one of: {', '.join(VALID_OUTCOMES)}")
        clean_verdict = (verdict or "").strip()
        if not clean_verdict:
            raise ValueError("verdict must not be empty.")

        now = utc_now_iso()
        addendum_recorded = False

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
            if room is None:
                raise RoomNotFoundError(f"Room '{norm_room}' does not exist.")

            member = conn.execute(
                "SELECT 1 FROM participants WHERE room_id = ? AND participant_id = ?",
                (norm_room, norm_me),
            ).fetchone()
            if member is None:
                raise ValueError(
                    f"Participant '{norm_me}' has not joined room '{norm_room}' and cannot conclude it."
                )

            already_concluded = room["status"] == "concluded"
            addenda: list[dict[str, Any]] = json.loads(room["addenda_json"] or "[]")

            if not already_concluded:
                transcript_path = room["transcript_path"] or str(_allocate_transcript_path(self.transcripts_dir, norm_room))
                conn.execute(
                    """
                    UPDATE rooms
                    SET status = 'concluded',
                        concluded_by = ?,
                        outcome = ?,
                        verdict = ?,
                        transcript_path = ?,
                        updated_at = ?,
                        revision = revision + 1
                    WHERE room_id = ?
                    """,
                    (norm_me, norm_outcome, clean_verdict, transcript_path, now, norm_room),
                )
            else:
                transcript_path = room["transcript_path"] or str(_allocate_transcript_path(self.transcripts_dir, norm_room))
                already_has_sender = any(a.get("participant_id") == norm_me for a in addenda)
                if norm_me != room["concluded_by"] and not already_has_sender:
                    addenda.append(
                        {
                            "participant_id": norm_me,
                            "outcome": norm_outcome,
                            "verdict": clean_verdict,
                            "recorded_at": now,
                        }
                    )
                    addendum_recorded = True
                    conn.execute(
                        "UPDATE rooms SET addenda_json = ?, transcript_path = ?, updated_at = ?, revision = revision + 1 WHERE room_id = ?",
                        (json.dumps(addenda, ensure_ascii=False), transcript_path, now, norm_room),
                    )
                elif not room["transcript_path"]:
                    conn.execute(
                        "UPDATE rooms SET transcript_path = ?, revision = revision + 1 WHERE room_id = ?",
                        (transcript_path, norm_room),
                    )

            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        latest, out_path = self._write_latest_transcript(norm_room)

        return {
            "status": "CONCLUDED",
            "already_concluded": already_concluded,
            "addendum_recorded": addendum_recorded,
            "room_id": norm_room,
            "concluded_by": latest["concluded_by"],
            "outcome": latest["outcome"],
            "verdict": latest["verdict"],
            "addenda": latest["addenda"],
            "total_messages": latest["total_messages"],
            "transcript_path": str(out_path),
            "next_action": (
                "The duel is concluded and the Markdown transcript has been saved. "
                "Stop calling duel tools and present the final verdict and any remaining disagreements to the user."
            ),
        }

    def get_status(self, room_id: str, include_messages: bool = True) -> dict[str, Any]:
        norm_room = normalize_room_id(room_id)
        conn = self._connect(readonly=True)
        try:
            room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
            if room is None:
                raise RoomNotFoundError(f"Room '{norm_room}' does not exist.")
            participants = self._fetch_participants(conn, norm_room)
            messages = self._fetch_messages(conn, norm_room) if include_messages else []
            sender_counts = self._fetch_sender_counts(conn, norm_room)
            total_messages = sum(sender_counts.values())
        finally:
            conn.close()

        current_round = max(sender_counts.values(), default=0)
        data: dict[str, Any] = {
            "room_id": room["room_id"],
            "topic": room["topic"],
            "locale": room["locale"],
            "status": room["status"],
            "current_round": current_round,
            "max_rounds": room["max_rounds"],
            "total_messages": total_messages,
            "participants": participants,
            "concluded_by": room["concluded_by"],
            "outcome": room["outcome"],
            "verdict": room["verdict"],
            "addenda": json.loads(_row_get(room, "addenda_json", "[]") or "[]"),
            "transcript_path": room["transcript_path"],
            "revision": int(_row_get(room, "revision", 0) or 0),
            "created_at": room["created_at"],
            "updated_at": room["updated_at"],
        }
        if include_messages:
            data["messages"] = messages
        return data

    def list_rooms(self, limit: int = 20, status_filter: str | None = None) -> list[dict[str, Any]]:
        clamped_limit = max(1, min(int(limit), 100))
        conn = self._connect(readonly=True)
        try:
            if status_filter and status_filter.strip():
                rows = conn.execute(
                    "SELECT * FROM rooms WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                    (status_filter.strip().lower(), clamped_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM rooms ORDER BY updated_at DESC LIMIT ?",
                    (clamped_limit,),
                ).fetchall()

            results: list[dict[str, Any]] = []
            for room in rows:
                p_rows = conn.execute(
                    "SELECT participant_id, client_label, model_label FROM participants WHERE room_id = ? ORDER BY joined_at ASC",
                    (room["room_id"],),
                ).fetchall()
                msg_count = conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE room_id = ?",
                    (room["room_id"],),
                ).fetchone()[0]
                results.append(
                    {
                        "room_id": room["room_id"],
                        "topic": room["topic"],
                        "locale": room["locale"],
                        "status": room["status"],
                        "max_rounds": room["max_rounds"],
                        "message_count": msg_count,
                        "participants": [dict(p) for p in p_rows],
                        "outcome": room["outcome"],
                        "transcript_path": room["transcript_path"],
                        "revision": int(_row_get(room, "revision", 0) or 0),
                        "updated_at": room["updated_at"],
                    }
                )
            return results
        finally:
            conn.close()

    def get_overview_snapshot(
        self,
        room_id: str | None = None,
        locale: str | None = None,
        host_locale: str | None = None,
        max_payload_bytes: int = OVERVIEW_MAX_PAYLOAD_BYTES,
        include_markdown: bool = True,
    ) -> dict[str, Any]:
        """Return a self-contained, localized snapshot for Antigravity MCP App and CLI watch viewer."""
        rooms = self.list_rooms(limit=30)
        selected_id: str | None = None

        if room_id and room_id.strip():
            selected_id = normalize_room_id(room_id)
        elif rooms:
            live_rooms = [r for r in rooms if r["status"] in ("active", "open")]
            selected_id = (live_rooms[0] if live_rooms else rooms[0])["room_id"]

        if selected_id is None:
            resolved = resolve_locale(explicit_locale=locale, host_locale=host_locale)
            return {
                "room": None,
                "rooms": [],
                "participants": [],
                "messages": [],
                "addenda": [],
                "markdown": "",
                "truncated": False,
                "resolved_locale": resolved,
                "available_locales": list(AVAILABLE_LOCALES),
                "ui_strings": get_ui_strings(resolved),
                "server_time": utc_now_iso(),
            }

        status = self.get_status(selected_id, include_messages=True)
        messages: list[dict[str, Any]] = list(status["messages"])
        participants: list[dict[str, Any]] = [dict(p) for p in status["participants"]]
        addenda: list[dict[str, Any]] = list(status["addenda"])

        resolved = resolve_locale(
            explicit_locale=locale,
            room_locale=status.get("locale"),
            host_locale=host_locale,
            sample_texts=_sample_room_texts(status, participants, messages),
        )
        ui_strings = get_ui_strings(resolved)

        avg_by_sender = _compute_avg_turn_seconds_by_sender(messages)
        latest_msg = messages[-1] if messages else None
        latest_seq = latest_msg["seq"] if latest_msg else 0
        latest_sender = latest_msg["sender"] if latest_msg else None
        now_ts = time.time()

        turns_by_sender: dict[str, int] = {}
        for m in messages:
            turns_by_sender[m["sender"]] = turns_by_sender.get(m["sender"], 0) + 1

        enriched_participants: list[dict[str, Any]] = []
        for p in participants:
            pid = p["participant_id"]
            seen_ts = parse_utc_iso(p.get("last_seen_at"))
            idle_sec = round(max(0.0, now_ts - seen_ts), 1) if seen_ts is not None else None
            p_turns = turns_by_sender.get(pid, 0)

            if status["status"] == "concluded":
                live_state = "done"
            elif latest_seq == 0:
                live_state = "thinking"
            elif latest_sender == pid:
                live_state = "waiting"
            elif int(p.get("last_read_seq") or 0) >= latest_seq:
                msg_ts = parse_utc_iso(latest_msg.get("created_at")) if latest_msg else None
                wait_sec = (now_ts - msg_ts) if msg_ts is not None else 0.0
                live_state = "stale" if wait_sec >= STALE_THINKING_SECONDS else "thinking"
            else:
                msg_ts = parse_utc_iso(latest_msg.get("created_at")) if latest_msg else None
                wait_sec = (now_ts - msg_ts) if msg_ts is not None else 0.0
                live_state = "stale" if wait_sec >= STALE_UNREAD_SECONDS else "unread"

            p["turns_used"] = p_turns
            p["avg_turn_seconds"] = avg_by_sender.get(pid)
            p["live_state"] = live_state
            p["seconds_since_seen"] = idle_sec
            enriched_participants.append(p)

        markdown = (
            _render_transcript_markdown(status, enriched_participants, messages, addenda, locale=resolved)
            if include_markdown
            else ""
        )
        room_meta = {
            "room_id": status["room_id"],
            "topic": status["topic"],
            "locale": status["locale"],
            "status": status["status"],
            "current_round": status["current_round"],
            "max_rounds": status["max_rounds"],
            "total_messages": status["total_messages"],
            "concluded_by": status["concluded_by"],
            "outcome": status["outcome"],
            "verdict": status["verdict"],
            "transcript_path": status["transcript_path"],
            "revision": status["revision"],
            "created_at": status["created_at"],
            "updated_at": status["updated_at"],
        }

        payload: dict[str, Any] = {
            "room": room_meta,
            "rooms": rooms,
            "participants": enriched_participants,
            "messages": messages,
            "addenda": addenda,
            "markdown": markdown,
            "truncated": False,
            "resolved_locale": resolved,
            "available_locales": list(AVAILABLE_LOCALES),
            "ui_strings": ui_strings,
            "server_time": utc_now_iso(),
        }

        # Guard against Antigravity's 1 MiB trajectory CallToolResult ceiling using O(n) size accounting.
        if max_payload_bytes > 0:
            encoded_size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            if encoded_size > max_payload_bytes:
                payload["truncated"] = True
                if payload["markdown"]:
                    md_budget = min(120_000, max(1000, max_payload_bytes // 3))
                    old_md_bytes = len(json.dumps(payload["markdown"], ensure_ascii=False).encode("utf-8"))
                    payload["markdown"] = _tail_utf8_bytes(payload["markdown"], md_budget)
                    new_md_bytes = len(json.dumps(payload["markdown"], ensure_ascii=False).encode("utf-8"))
                    encoded_size -= old_md_bytes - new_md_bytes

                trimmed_msgs = [dict(m) for m in messages]
                payload["messages"] = trimmed_msgs
                for i in range(len(trimmed_msgs)):
                    if encoded_size <= max_payload_bytes:
                        break
                    content = trimmed_msgs[i]["content"]
                    if len(content) > 400:
                        old_bytes = len(json.dumps(content, ensure_ascii=False).encode("utf-8"))
                        new_content = content[:400] + "\n\n... [truncated]"
                        new_bytes = len(json.dumps(new_content, ensure_ascii=False).encode("utf-8"))
                        trimmed_msgs[i]["content"] = new_content
                        encoded_size -= old_bytes - new_bytes

                while len(trimmed_msgs) > 4 and encoded_size > max_payload_bytes:
                    removed = trimmed_msgs.pop(0)
                    encoded_size -= len(json.dumps(removed, ensure_ascii=False).encode("utf-8")) + 1

                # Final exact check against JSON separator / flag overhead.
                while len(trimmed_msgs) > 4 and len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > max_payload_bytes:
                    trimmed_msgs.pop(0)

        return payload

    def _transcript_lock_path(self) -> Path:
        return self.db_path.with_suffix(".transcript.lock")

    def _write_latest_transcript(self, norm_room: str, locale: str | None = None) -> tuple[dict[str, Any], Path]:
        if self.readonly:
            raise ValueError("Cannot write transcript from a readonly DuelStore.")
        with _TRANSCRIPT_WRITE_LOCK, _cross_process_lock(self._transcript_lock_path()):
            latest = self.get_status(norm_room, include_messages=True)
            if not latest.get("transcript_path"):
                raise ValueError(f"Room '{norm_room}' has no allocated transcript_path.")
            out_path = Path(latest["transcript_path"])
            _atomic_write_text(
                out_path,
                _render_transcript_markdown(
                    latest,
                    latest["participants"],
                    latest["messages"],
                    latest.get("addenda"),
                    locale=locale,
                ),
            )
            return latest, out_path

    def export_transcript(self, room_id: str, locale: str | None = None) -> Path:
        if self.readonly:
            raise ValueError("Cannot export transcript from a readonly DuelStore.")
        norm_room = normalize_room_id(room_id)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            room = conn.execute("SELECT room_id, transcript_path FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
            if room is None:
                raise RoomNotFoundError(f"Room '{norm_room}' does not exist.")
            if not room["transcript_path"]:
                allocated = str(_allocate_transcript_path(self.transcripts_dir, room["room_id"]))
                conn.execute(
                    "UPDATE rooms SET transcript_path = ?, revision = revision + 1 WHERE room_id = ?",
                    (allocated, room["room_id"]),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        _, out_path = self._write_latest_transcript(norm_room, locale=locale)
        return out_path

    @staticmethod
    def _all_participants_reached_limit(
        participant_ids: list[str],
        sender_counts: dict[str, int],
        max_rounds: int,
    ) -> bool:
        return len(participant_ids) >= 2 and all(sender_counts.get(pid, 0) >= max_rounds for pid in participant_ids)

    def _fetch_participants(self, conn: sqlite3.Connection, room_id: str) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT participant_id, client_label, model_label, stance, joined_at, last_seen_at, last_read_seq "
                "FROM participants WHERE room_id = ? ORDER BY joined_at ASC",
                (room_id,),
            ).fetchall()
        ]

    def _fetch_sender_counts(self, conn: sqlite3.Connection, room_id: str) -> dict[str, int]:
        rows = conn.execute(
            "SELECT sender, COUNT(*) AS cnt FROM messages WHERE room_id = ? GROUP BY sender",
            (room_id,),
        ).fetchall()
        return {row["sender"]: int(row["cnt"]) for row in rows}

    def _fetch_messages(self, conn: sqlite3.Connection, room_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT seq, sender, round_num, stance_tag, content, agreements_json, objections_json, created_at "
            "FROM messages WHERE room_id = ? ORDER BY seq ASC",
            (room_id,),
        ).fetchall()
        return [self._row_to_message(r) for r in rows]

    def _fetch_unread_peer_messages(
        self,
        conn: sqlite3.Connection,
        room_id: str,
        participant_id: str,
        after_seq: int,
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT seq, sender, round_num, stance_tag, content, agreements_json, objections_json, created_at "
            "FROM messages WHERE room_id = ? AND seq > ? AND sender != ? ORDER BY seq ASC",
            (room_id, after_seq, participant_id),
        ).fetchall()
        return [self._row_to_message(r) for r in rows]

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "seq": row["seq"],
            "sender": row["sender"],
            "round": row["round_num"],
            "stance_tag": row["stance_tag"],
            "content": row["content"],
            "agreements": json.loads(row["agreements_json"] or "[]"),
            "objections": json.loads(row["objections_json"] or "[]"),
            "created_at": row["created_at"],
        }

    @staticmethod
    def _concluded_payload(room: sqlite3.Row, participant_id: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "status": "CONCLUDED",
            "room_id": room["room_id"],
            "participant_id": participant_id,
            "concluded_by": room["concluded_by"],
            "outcome": room["outcome"],
            "verdict": room["verdict"],
            "addenda": json.loads(room["addenda_json"] or "[]"),
            "total_messages": len(messages),
            "transcript_path": room["transcript_path"],
            "next_action": (
                "The duel has concluded. Stop looping and summarize the verdict, agreed points, "
                "and any unresolved disagreements clearly for the user."
            ),
        }

    @staticmethod
    def _reply_guidance(my_turns_used: int, max_rounds: int, round_limit_reached: bool) -> str:
        if round_limit_reached:
            return (
                f"Final round ({max_rounds}/{max_rounds}) completed by all participants! "
                "Do not open another round. Evaluate your peer's closing argument and call conclude_duel "
                "with outcome='consensus', 'conceded', or 'deadlock' plus a clear final verdict."
            )
        remaining = max(0, max_rounds - my_turns_used)
        if remaining == 0:
            return (
                f"You have used all {my_turns_used}/{max_rounds} of your turns. "
                "Evaluate your peer's reply and call conclude_duel (or wait_for_peer if your peer still has a turn left)."
            )
        return (
            f"Your turns used: {my_turns_used}/{max_rounds} ({remaining} turn(s) remaining for you). "
            "Evaluate the peer's argument rigorously using your own conversation context and facts—do NOT blindly agree or blend incompatible designs just to be polite. "
            "If genuinely persuaded or agreed, call conclude_duel; otherwise call send_and_wait with explicit agreements and concrete objections."
        )
