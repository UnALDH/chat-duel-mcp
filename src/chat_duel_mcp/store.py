"""SQLite WAL state store, atomic turn-taking, low-lock long-poll wait, and Markdown transcript exporter."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_DATA_DIR = Path.home() / ".chat-duel-mcp"
DEFAULT_MAX_ROUNDS = 4
MIN_WAIT_SECONDS = 1
MAX_WAIT_SECONDS = 45
DEFAULT_WAIT_SECONDS = 25
POLL_INTERVAL_SECONDS = 0.25
HEARTBEAT_INTERVAL_SECONDS = 5.0

VALID_STANCE_TAGS = ("opening", "rebuttal", "proposal", "concession", "final")
VALID_OUTCOMES = ("consensus", "conceded", "deadlock", "max_rounds")

_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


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

    # Keep Unicode word characters (\w), dots, and hyphens; collapse spaces & unsafe chars into '-'.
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


def _render_transcript_markdown(
    room: dict[str, Any],
    participants: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    addenda: list[dict[str, Any]] | None = None,
) -> str:
    lines: list[str] = [
        f"# Chat Duel Transcript — `{room['room_id']}`",
        "",
        f"- **Topic:** {room.get('topic') or '(unspecified)'}",
        f"- **Status:** `{room.get('status')}`",
        f"- **Outcome:** `{room.get('outcome') or 'in-progress'}`",
        f"- **Max Rounds:** {room.get('max_rounds')}",
        f"- **Created:** {room.get('created_at')}",
        f"- **Updated:** {room.get('updated_at')}",
        "",
        "## Participants",
        "",
    ]
    for p in participants:
        client = f" ({p['client_label']})" if p.get("client_label") else ""
        stance = f" — {p['stance']}" if p.get("stance") else ""
        lines.append(f"- **`{p['participant_id']}`**{client}{stance}")

    if room.get("verdict"):
        lines.extend(
            [
                "",
                "## Final Verdict",
                "",
                f"> Concluded by `{room.get('concluded_by')}` (`{room.get('outcome')}`)",
                "",
                room["verdict"],
            ]
        )

    if addenda:
        lines.extend(["", "## Peer Closing Addendum", ""])
        for item in addenda:
            lines.append(
                f"### `{item.get('participant_id', 'peer')}` (`{item.get('outcome', 'note')}`) · *{item.get('recorded_at', '')}*"
            )
            lines.append("")
            lines.append(item.get("verdict", ""))
            lines.append("")

    lines.extend(["", "## Debate Log", ""])
    for msg in messages:
        lines.append(
            f"### #{msg['seq']} · Round {msg['round']} · `{msg['sender']}` (`{msg['stance_tag']}`)"
        )
        lines.append(f"*{msg['created_at']}*")
        lines.append("")
        lines.append(msg["content"])
        if msg.get("agreements"):
            lines.append("")
            lines.append("**Accepted points:**")
            for item in msg["agreements"]:
                lines.append(f"- {item}")
        if msg.get("objections"):
            lines.append("")
            lines.append("**Unresolved objections:**")
            for item in msg["objections"]:
                lines.append(f"- {item}")
        lines.append("")

    return "\n".join(lines)


class DuelStore:
    """Concurrency-safe SQLite WAL store shared across independent MCP server processes."""

    def __init__(self, db_path: str | Path | None = None, transcripts_dir: str | Path | None = None) -> None:
        self.db_path = resolve_default_db_path(db_path)
        self.transcripts_dir = resolve_default_transcripts_dir(self.db_path, transcripts_dir)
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
        conn = self._connect()
        try:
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
                    addenda_json TEXT NOT NULL DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS participants (
                    room_id TEXT NOT NULL,
                    participant_id TEXT NOT NULL,
                    client_label TEXT NOT NULL DEFAULT '',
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
            # Idempotent schema migration for pre-v1.1 databases.
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(rooms)").fetchall()}
            if "addenda_json" not in cols:
                conn.execute("ALTER TABLE rooms ADD COLUMN addenda_json TEXT NOT NULL DEFAULT '[]'")
        finally:
            conn.close()

    def join_room(
        self,
        room_id: str,
        participant_id: str | None = None,
        topic: str = "",
        stance: str = "",
        client_label: str = "",
        max_rounds: int | None = None,
        reset: bool = False,
        rejoin: bool = False,
    ) -> dict[str, Any]:
        norm_room = normalize_room_id(room_id)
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
                    INSERT INTO rooms (room_id, topic, status, max_rounds, created_at, updated_at, addenda_json)
                    VALUES (?, ?, 'open', ?, ?, ?, '[]')
                    """,
                    (norm_room, topic.strip(), rounds, now, now),
                )
                room_row = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
                created_new = True
            else:
                created_new = False
                if topic.strip() and not existing["topic"]:
                    conn.execute(
                        "UPDATE rooms SET topic = ?, updated_at = ? WHERE room_id = ?",
                        (topic.strip(), now, norm_room),
                    )
                room_row = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()

            existing_participants = self._fetch_participants(conn, norm_room)
            existing_ids = {p["participant_id"] for p in existing_participants}

            # Choose or disambiguate participant_id so two windows never silently collide.
            requested = normalize_participant_name(participant_id or "")
            if not requested or requested.lower() == "auto":
                prefix = normalize_participant_name(client_label) or "side"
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

            # Sync last_read_seq to current MAX(seq) since existing_messages are returned in full below.
            messages = self._fetch_messages(conn, norm_room)
            max_existing_seq = messages[-1]["seq"] if messages else 0

            if assigned_id in existing_ids:
                conn.execute(
                    """
                    UPDATE participants
                    SET stance = CASE WHEN ? != '' THEN ? ELSE stance END,
                        client_label = CASE WHEN ? != '' THEN ? ELSE client_label END,
                        last_seen_at = ?,
                        last_read_seq = MAX(last_read_seq, ?)
                    WHERE room_id = ? AND participant_id = ?
                    """,
                    (
                        stance.strip(),
                        stance.strip(),
                        client_label.strip(),
                        client_label.strip(),
                        now,
                        max_existing_seq,
                        norm_room,
                        assigned_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO participants (room_id, participant_id, client_label, stance, joined_at, last_seen_at, last_read_seq)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (norm_room, assigned_id, client_label.strip(), stance.strip(), now, now, max_existing_seq),
                )

            participants = self._fetch_participants(conn, norm_room)

            if room_row["status"] == "open" and len(participants) >= 2:
                conn.execute("UPDATE rooms SET status = 'active', updated_at = ? WHERE room_id = ?", (now, norm_room))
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
            _atomic_write_text(archive_path, _render_transcript_markdown(old_room, old_participants, old_msgs, old_addenda))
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
                "If you are opening the debate, call send_and_wait now with your opening proposal (stance_tag='opening'). "
                "If you are waiting for the other session to open first, call wait_for_peer."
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
                raise ValueError(f"Room '{norm_room}' does not exist. Call join_duel first.")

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

            # Hard pre-insert circuit breaker: never allow a participant to exceed max_rounds turns.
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
                "UPDATE rooms SET updated_at = ?, status = CASE WHEN status = 'open' THEN 'active' ELSE status END WHERE room_id = ?",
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

        # Simultaneous opening protection: return unread peer messages immediately instead of hanging.
        if unread_before_send:
            return {
                "status": "ROUND_LIMIT_REACHED" if all_reached else "PEER_REPLIED",
                "room_id": norm_room,
                "participant_id": norm_sender,
                "sent": sent_meta,
                "round": round_num,
                "max_rounds": max_rounds,
                "round_limit_reached": all_reached,
                "new_messages": unread_before_send,
                "next_action": self._reply_guidance(round_num, max_rounds, all_reached),
            }

        # Only stop waiting immediately if ALL participants in the room have completed their final round.
        if all_reached:
            return {
                "status": "ROUND_LIMIT_REACHED",
                "room_id": norm_room,
                "participant_id": norm_sender,
                "sent": sent_meta,
                "round": round_num,
                "max_rounds": max_rounds,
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

        # Validate membership once and reuse a single read-only connection throughout the wait window.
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

        snapshot = self.get_status(norm_room, include_messages=False)
        peers = [p for p in snapshot["participants"] if p["participant_id"] != norm_me]
        return {
            "status": "PEER_THINKING",
            "room_id": norm_room,
            "participant_id": norm_me,
            "waited_seconds": clamped_wait,
            "round": snapshot["current_round"],
            "max_rounds": snapshot["max_rounds"],
            "peers": peers,
            "new_messages": [],
            "next_action": (
                "No new peer message arrived within the wait window. "
                "The peer may still be thinking, verifying workspace files, or joining the room. "
                "Call wait_for_peer again (up to ~8 retries) unless the user asked you to stop."
            ),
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
                raise ValueError(f"Room '{norm_room}' does not exist. Call join_duel first.")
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
                raise ValueError(f"Room '{norm_room}' does not exist. Call join_duel first.")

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
                current_round = max(sender_counts.values(), default=1)
                limit_hit = self._all_participants_reached_limit(participant_ids, sender_counts, max_rounds)
                conn.execute("COMMIT")
                return {
                    "status": "ROUND_LIMIT_REACHED" if limit_hit else "PEER_REPLIED",
                    "room_id": norm_room,
                    "participant_id": norm_me,
                    "round": current_round,
                    "max_rounds": max_rounds,
                    "round_limit_reached": limit_hit,
                    "new_messages": unread,
                    "next_action": self._reply_guidance(current_round, max_rounds, limit_hit),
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
                raise ValueError(f"Room '{norm_room}' does not exist.")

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
                        updated_at = ?
                    WHERE room_id = ?
                    """,
                    (norm_me, norm_outcome, clean_verdict, transcript_path, now, norm_room),
                )
            else:
                # Preserve closing perspective from the second participant in case of simultaneous conclusion.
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
                        "UPDATE rooms SET addenda_json = ?, transcript_path = ?, updated_at = ? WHERE room_id = ?",
                        (json.dumps(addenda, ensure_ascii=False), transcript_path, now, norm_room),
                    )
                elif not room["transcript_path"]:
                    conn.execute(
                        "UPDATE rooms SET transcript_path = ? WHERE room_id = ?",
                        (transcript_path, norm_room),
                    )

            room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
            participants = self._fetch_participants(conn, norm_room)
            messages = self._fetch_messages(conn, norm_room)
            room_dict = dict(room)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        # Perform Markdown file I/O strictly outside the SQLite transaction, refreshing in-place atomically.
        out_path = Path(room_dict["transcript_path"])
        _atomic_write_text(out_path, _render_transcript_markdown(room_dict, participants, messages, addenda))

        return {
            "status": "CONCLUDED",
            "already_concluded": already_concluded,
            "addendum_recorded": addendum_recorded,
            "room_id": norm_room,
            "concluded_by": room_dict["concluded_by"],
            "outcome": room_dict["outcome"],
            "verdict": room_dict["verdict"],
            "addenda": addenda,
            "total_messages": len(messages),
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
                raise ValueError(f"Room '{norm_room}' does not exist.")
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
            "status": room["status"],
            "current_round": current_round,
            "max_rounds": room["max_rounds"],
            "total_messages": total_messages,
            "participants": participants,
            "concluded_by": room["concluded_by"],
            "outcome": room["outcome"],
            "verdict": room["verdict"],
            "addenda": json.loads(room["addenda_json"] or "[]"),
            "transcript_path": room["transcript_path"],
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
                    "SELECT participant_id, client_label FROM participants WHERE room_id = ? ORDER BY joined_at ASC",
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
                        "status": room["status"],
                        "max_rounds": room["max_rounds"],
                        "message_count": msg_count,
                        "participants": [dict(p) for p in p_rows],
                        "outcome": room["outcome"],
                        "transcript_path": room["transcript_path"],
                        "updated_at": room["updated_at"],
                    }
                )
            return results
        finally:
            conn.close()

    def export_transcript(self, room_id: str) -> Path:
        status = self.get_status(room_id, include_messages=True)
        existing_path = status.get("transcript_path")
        out_path = Path(existing_path) if existing_path else _allocate_transcript_path(self.transcripts_dir, status["room_id"])
        _atomic_write_text(
            out_path,
            _render_transcript_markdown(status, status["participants"], status["messages"], status.get("addenda")),
        )
        if not existing_path:
            conn = self._connect()
            try:
                conn.execute("UPDATE rooms SET transcript_path = ? WHERE room_id = ?", (str(out_path), status["room_id"]))
            finally:
                conn.close()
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
                "SELECT participant_id, client_label, stance, joined_at, last_seen_at, last_read_seq "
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
    def _reply_guidance(current_round: int, max_rounds: int, round_limit_reached: bool) -> str:
        if round_limit_reached:
            return (
                f"Final round ({current_round}/{max_rounds}) completed by all participants! "
                "Do not open another round. Evaluate your peer's closing argument and call conclude_duel "
                "with outcome='consensus', 'conceded', or 'deadlock' plus a clear final verdict."
            )
        remaining = max(0, max_rounds - current_round)
        return (
            f"Round {current_round}/{max_rounds} ({remaining} round(s) remaining). "
            "Evaluate the peer's argument rigorously using your own conversation context and facts—do NOT blindly agree or blend incompatible designs just to be polite. "
            "If genuinely persuaded or agreed, call conclude_duel; otherwise call send_and_wait with explicit agreements and concrete objections."
        )
