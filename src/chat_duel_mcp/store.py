"""SQLite WAL state store, atomic turn-taking, blind opening, objection ledger, and live snapshots."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .i18n import AVAILABLE_LOCALES, get_ui_strings, normalize_locale, resolve_locale
from .locks import atomic_write_text, cross_process_lock
from .telemetry import (
    DEFAULT_WAIT_SECONDS,
    STALE_THINKING_SECONDS,
    STALE_UNREAD_SECONDS,
    THINKING_WAIT_SECONDS,
    build_objection_ledger,
    compute_avg_turn_seconds_by_sender,
    compute_waiting_telemetry,
    enrich_participants_live_state,
    parse_utc_iso,
)
from .transcript import (
    allocate_transcript_path,
    render_transcript_markdown,
    safe_filename_stem,
    sample_room_texts,
    tail_utf8_bytes,
)

DEFAULT_DATA_DIR = Path.home() / ".chat-duel-mcp"
DEFAULT_MAX_ROUNDS = 4
MIN_WAIT_SECONDS = 1
MAX_WAIT_SECONDS = 45
POLL_INTERVAL_SECONDS = 0.25
HEARTBEAT_INTERVAL_SECONDS = 5.0
OVERVIEW_MAX_PAYLOAD_BYTES = 700_000

VALID_STANCE_TAGS = ("opening", "rebuttal", "proposal", "concession", "final")
VALID_OUTCOMES = ("consensus", "conceded", "deadlock", "max_rounds")
VALID_OBJECTION_STATUSES = ("addressed", "conceded", "unresolved")

_TRANSCRIPT_WRITE_LOCK = threading.Lock()

# Backward-compatible re-exports for internal helpers moved into dedicated modules.
_atomic_write_text = atomic_write_text
_cross_process_lock = cross_process_lock
_safe_filename_stem = safe_filename_stem
_allocate_transcript_path = allocate_transcript_path
_render_transcript_markdown = render_transcript_markdown
_sample_room_texts = sample_room_texts
_tail_utf8_bytes = tail_utf8_bytes
_compute_avg_turn_seconds_by_sender = compute_avg_turn_seconds_by_sender

__all__ = [
    "DEFAULT_DATA_DIR",
    "DEFAULT_MAX_ROUNDS",
    "DEFAULT_WAIT_SECONDS",
    "MIN_WAIT_SECONDS",
    "MAX_WAIT_SECONDS",
    "THINKING_WAIT_SECONDS",
    "STALE_UNREAD_SECONDS",
    "STALE_THINKING_SECONDS",
    "OVERVIEW_MAX_PAYLOAD_BYTES",
    "VALID_STANCE_TAGS",
    "VALID_OUTCOMES",
    "VALID_OBJECTION_STATUSES",
    "RoomNotFoundError",
    "DuelStore",
    "utc_now_iso",
    "parse_utc_iso",
    "resolve_default_db_path",
    "resolve_default_transcripts_dir",
    "normalize_room_id",
    "normalize_participant_name",
    "build_objection_ledger",
]


class RoomNotFoundError(ValueError):
    """Raised when a requested duel room does not exist."""


def _row_get(row: sqlite3.Row, key: str, default: Any = None) -> Any:
    return row[key] if key in row.keys() else default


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


def _normalize_points(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        return [stripped] if stripped else []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    raise ValueError("Points list must be a string or list of strings.")


def _normalize_addressed_objections(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("addressed_objections must be a list of objects.")
    normalized: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Each item in addressed_objections must be an object with 'id' and 'status'.")
        oid = str(item.get("id") or "").strip().upper()
        status = str(item.get("status") or "").strip().lower()
        note = str(item.get("note") or "").strip()[:400]
        if not oid:
            raise ValueError("Each item in addressed_objections requires a non-empty 'id' (e.g. 'O1').")
        if status not in VALID_OBJECTION_STATUSES:
            raise ValueError(f"Objection status must be one of: {', '.join(VALID_OBJECTION_STATUSES)}.")
        normalized.append({"id": oid, "status": status, "note": note})
    return normalized


def _is_blind_locked(blind_opening: bool, room_status: str, participants: list[dict[str, Any]], messages: list[dict[str, Any]]) -> bool:
    if not blind_opening or room_status == "concluded":
        return False
    required = max(2, len(participants))
    r1_senders = {m["sender"] for m in messages if int(m["round"]) == 1}
    return len(r1_senders) < required


def _seal_message(msg: dict[str, Any]) -> dict[str, Any]:
    return {
        "seq": msg["seq"],
        "sender": msg["sender"],
        "round": msg["round"],
        "stance_tag": msg["stance_tag"],
        "content": "",
        "agreements": [],
        "objections": [],
        "objection_items": [],
        "addressed_objections": [],
        "changed_mind_because": "",
        "created_at": msg["created_at"],
        "sealed": True,
    }


def _format_open_objections_hint(unresolved: list[dict[str, Any]]) -> str:
    if not unresolved:
        return ""
    tracked = [u for u in unresolved if not u.get("legacy")]
    if not tracked:
        return ""
    preview = ", ".join(
        f"{u['id']} ({u['text'][:48]}{'...' if len(u['text']) > 48 else ''})" for u in tracked[:6]
    )
    extra = f" (+{len(tracked) - 6} more)" if len(tracked) > 6 else ""
    return (
        f" Open objections to track: {preview}{extra}. "
        "Please reference them via addressed_objections=[{id, status: 'addressed'|'conceded'|'unresolved', note}]."
    )


def _empty_overview(locale: str | None = None, host_locale: str | None = None) -> dict[str, Any]:
    resolved = resolve_locale(explicit_locale=locale, host_locale=host_locale)
    return {
        "room": None,
        "rooms": [],
        "participants": [],
        "messages": [],
        "addenda": [],
        "ledger": {"items": [], "unresolved": [], "resolved": [], "agreements": []},
        "markdown": "",
        "truncated": False,
        "resolved_locale": resolved,
        "available_locales": list(AVAILABLE_LOCALES),
        "ui_strings": get_ui_strings(resolved),
        "server_time": utc_now_iso(),
    }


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
        with cross_process_lock(init_lock):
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
                            revision INTEGER NOT NULL DEFAULT 0,
                            blind_opening INTEGER NOT NULL DEFAULT 0,
                            next_objection_seq INTEGER NOT NULL DEFAULT 1,
                            concluded_reason TEXT NOT NULL DEFAULT ''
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
                            objection_items_json TEXT NOT NULL DEFAULT '[]',
                            addressed_objections_json TEXT NOT NULL DEFAULT '[]',
                            changed_mind_because TEXT NOT NULL DEFAULT '',
                            created_at TEXT NOT NULL,
                            UNIQUE(room_id, seq),
                            FOREIGN KEY (room_id) REFERENCES rooms(room_id) ON DELETE CASCADE
                        );

                        CREATE INDEX IF NOT EXISTS idx_messages_room_seq ON messages(room_id, seq);
                        """
                    )
                    # Idempotent schema migrations for v0.1, v1.1, v1.2, and v1.3 databases.
                    room_cols = {row["name"] for row in conn.execute("PRAGMA table_info(rooms)").fetchall()}
                    if "addenda_json" not in room_cols:
                        conn.execute("ALTER TABLE rooms ADD COLUMN addenda_json TEXT NOT NULL DEFAULT '[]'")
                    if "locale" not in room_cols:
                        conn.execute("ALTER TABLE rooms ADD COLUMN locale TEXT NOT NULL DEFAULT ''")
                    if "revision" not in room_cols:
                        conn.execute("ALTER TABLE rooms ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
                    if "blind_opening" not in room_cols:
                        conn.execute("ALTER TABLE rooms ADD COLUMN blind_opening INTEGER NOT NULL DEFAULT 0")
                    if "next_objection_seq" not in room_cols:
                        conn.execute("ALTER TABLE rooms ADD COLUMN next_objection_seq INTEGER NOT NULL DEFAULT 1")
                    if "concluded_reason" not in room_cols:
                        conn.execute("ALTER TABLE rooms ADD COLUMN concluded_reason TEXT NOT NULL DEFAULT ''")

                    part_cols = {row["name"] for row in conn.execute("PRAGMA table_info(participants)").fetchall()}
                    if "model_label" not in part_cols:
                        conn.execute("ALTER TABLE participants ADD COLUMN model_label TEXT NOT NULL DEFAULT ''")

                    msg_cols = {row["name"] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
                    if "objection_items_json" not in msg_cols:
                        conn.execute("ALTER TABLE messages ADD COLUMN objection_items_json TEXT NOT NULL DEFAULT '[]'")
                    if "addressed_objections_json" not in msg_cols:
                        conn.execute("ALTER TABLE messages ADD COLUMN addressed_objections_json TEXT NOT NULL DEFAULT '[]'")
                    if "changed_mind_because" not in msg_cols:
                        conn.execute("ALTER TABLE messages ADD COLUMN changed_mind_because TEXT NOT NULL DEFAULT ''")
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
        blind_opening: bool = False,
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
                    old_addenda = json.loads(_row_get(existing, "addenda_json", "[]") or "[]")
                    old_path = existing["transcript_path"]
                    if not old_path or not Path(old_path).exists() or existing["status"] != "concluded":
                        archive_snapshot = (dict(existing), old_participants, old_msgs, old_addenda)
                conn.execute("DELETE FROM rooms WHERE room_id = ?", (norm_room,))
                existing = None

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO rooms (
                        room_id, topic, status, max_rounds, created_at, updated_at,
                        addenda_json, locale, revision, blind_opening, next_objection_seq
                    )
                    VALUES (?, ?, 'open', ?, ?, ?, '[]', ?, 0, ?, 1)
                    """,
                    (norm_room, topic.strip(), rounds, now, now, norm_locale, 1 if blind_opening else 0),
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
                if norm_locale and not _row_get(existing, "locale", ""):
                    conn.execute(
                        "UPDATE rooms SET locale = ?, updated_at = ?, revision = revision + 1 WHERE room_id = ?",
                        (norm_locale, now, norm_room),
                    )
                existing_msgs_count = conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE room_id = ?", (norm_room,)
                ).fetchone()[0]
                if blind_opening and not int(_row_get(existing, "blind_opening", 0) or 0) and existing_msgs_count == 0:
                    conn.execute(
                        "UPDATE rooms SET blind_opening = 1, updated_at = ?, revision = revision + 1 WHERE room_id = ?",
                        (now, norm_room),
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
            # Determine tentative participants list including the newly joining seat for blind-lock check.
            tentative_parts = list(existing_participants)
            if assigned_id not in existing_ids:
                tentative_parts.append({"participant_id": assigned_id})
            blind_enabled = bool(int(_row_get(room_row, "blind_opening", 0) or 0))
            blind_locked = _is_blind_locked(blind_enabled, room_row["status"], tentative_parts, messages)

            # During blind opening, keep sealed peer Round 1 messages unread so both unlock simultaneously.
            if blind_locked:
                sync_seq = max(
                    (m["seq"] for m in messages if int(m["round"]) != 1 or m["sender"] == assigned_id),
                    default=0,
                )
            else:
                sync_seq = messages[-1]["seq"] if messages else 0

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
                        sync_seq,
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
                    (norm_room, assigned_id, clean_client, clean_model, stance.strip(), now, now, sync_seq),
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
            archive_path = allocate_transcript_path(self.transcripts_dir, norm_room, suffix="archived")
            atomic_write_text(
                archive_path,
                render_transcript_markdown(old_room, old_participants, old_msgs, old_addenda),
            )
            archived_previous_transcript = str(archive_path)

        visible_messages = [
            m for m in messages if not (blind_locked and int(m["round"]) == 1 and m["sender"] != assigned_id)
        ]
        sealed_peer_count = len(messages) - len(visible_messages)

        is_concluded = room_row["status"] == "concluded"
        if is_concluded:
            next_action = (
                f"Room '{norm_room}' is already concluded ({room_row['outcome']}). "
                "Call join_duel with reset=true to start a fresh duel in this room, or pick a new room_id."
            )
        elif blind_locked:
            if sealed_peer_count > 0:
                next_action = (
                    f"You joined as '{assigned_id}'. Blind opening is active and {sealed_peer_count} sealed Round 1 opening(s) "
                    "are already waiting. Submit your independent Round 1 proposal via send_and_wait(stance_tag='opening') to unlock both simultaneously."
                )
            else:
                next_action = (
                    f"You joined as '{assigned_id}'. Blind opening is active: submit your independent Round 1 opening via "
                    "send_and_wait(stance_tag='opening'); it stays sealed until all sides submit Round 1."
                )
        elif visible_messages:
            next_action = (
                f"You joined as '{assigned_id}' (cursor synced to #{sync_seq}). "
                f"There are already {len(visible_messages)} message(s) in the room. "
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
            "locale": _row_get(room_row, "locale", ""),
            "max_rounds": room_row["max_rounds"],
            "blind_opening": blind_enabled,
            "blind_locked": blind_locked,
            "sealed_peer_count": sealed_peer_count,
            "participants": participants,
            "existing_messages": visible_messages,
            "verdict": room_row["verdict"],
            "outcome": room_row["outcome"],
            "addenda": json.loads(_row_get(room_row, "addenda_json", "[]") or "[]"),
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
        addressed_objections: list[dict[str, Any]] | None = None,
        changed_mind_because: str = "",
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

        clean_reason = (changed_mind_because or "").strip()[:600]
        if tag == "concession" and not clean_reason:
            raise ValueError(
                "When stance_tag is 'concession', provide 'changed_mind_because' explaining the concrete counterexample or evidence."
            )

        agree_list = _normalize_points(agreements)
        object_list = _normalize_points(objections)
        addressed_list = _normalize_addressed_objections(addressed_objections)
        now = utc_now_iso()
        blind_unlocked_now = False
        blind_locked_after = False
        assigned_objection_items: list[dict[str, str]] = []
        open_objections: list[dict[str, Any]] = []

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
            max_rounds = int(room["max_rounds"])
            blind_enabled = bool(int(_row_get(room, "blind_opening", 0) or 0))
            participants = self._fetch_participants(conn, norm_room)
            participant_ids = [p["participant_id"] for p in participants]
            existing_msgs = self._fetch_messages(conn, norm_room)
            blind_locked_before = _is_blind_locked(blind_enabled, room["status"], participants, existing_msgs)

            sender_counts = self._fetch_sender_counts(conn, norm_room)
            sender_turn = sender_counts.get(norm_sender, 0) + 1

            if sender_turn > max_rounds:
                unread_before_send = self._fetch_unread_peer_messages(conn, norm_room, norm_sender, prev_cursor)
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

            # Assign monotonic short IDs (O1, O2, ...) to new objections for the room ledger.
            next_obj_seq = int(_row_get(room, "next_objection_seq", 1) or 1)
            for obj_text in object_list:
                assigned_objection_items.append({"id": f"O{next_obj_seq}", "text": obj_text})
                next_obj_seq += 1

            conn.execute(
                """
                INSERT INTO messages (
                    room_id, seq, sender, round_num, stance_tag, content,
                    agreements_json, objections_json, objection_items_json,
                    addressed_objections_json, changed_mind_because, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    json.dumps(assigned_objection_items, ensure_ascii=False),
                    json.dumps(addressed_list, ensure_ascii=False),
                    clean_reason,
                    now,
                ),
            )

            all_msgs_after = self._fetch_messages(conn, norm_room)
            blind_locked_after = _is_blind_locked(blind_enabled, room["status"], participants, all_msgs_after)
            blind_unlocked_now = blind_locked_before and not blind_locked_after

            unread_before_send = [
                m
                for m in all_msgs_after
                if m["seq"] > prev_cursor and m["seq"] < new_seq and m["sender"] != norm_sender
            ]
            if blind_locked_after:
                unread_before_send = [m for m in unread_before_send if int(m["round"]) != 1]
                # Keep cursor below any still-sealed peer Round 1 message so we wake up on unlock.
                new_cursor = prev_cursor
            else:
                new_cursor = new_seq

            conn.execute(
                "UPDATE participants SET last_read_seq = MAX(last_read_seq, ?), last_seen_at = ? "
                "WHERE room_id = ? AND participant_id = ?",
                (new_cursor, now, norm_room, norm_sender),
            )
            conn.execute(
                "UPDATE rooms SET updated_at = ?, revision = revision + 1, next_objection_seq = ?, "
                "status = CASE WHEN status = 'open' THEN 'active' ELSE status END WHERE room_id = ?",
                (now, next_obj_seq, norm_room),
            )

            sender_counts[norm_sender] = sender_turn
            all_reached = self._all_participants_reached_limit(participant_ids, sender_counts, max_rounds)
            if not blind_locked_after:
                open_objections = build_objection_ledger(all_msgs_after)["unresolved"]
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        sent_meta: dict[str, Any] = {
            "seq": new_seq,
            "round": round_num,
            "max_rounds": max_rounds,
            "stance_tag": tag,
        }
        if assigned_objection_items:
            sent_meta["objection_ids"] = [item["id"] for item in assigned_objection_items]

        if unread_before_send:
            my_remaining = max(0, max_rounds - sender_turn)
            resp: dict[str, Any] = {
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
                "open_objections": open_objections,
                "next_action": (
                    ("Blind opening unlocked! Both Round 1 statements are now visible. " if blind_unlocked_now else "")
                    + self._reply_guidance(sender_turn, max_rounds, all_reached, open_objections)
                ),
            }
            if blind_unlocked_now:
                resp["blind_unlocked"] = True
            return resp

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
                "open_objections": open_objections,
                "next_action": (
                    f"All participants have completed the final round ({round_num}/{max_rounds}). "
                    "Call conclude_duel now with an honest outcome ('consensus', 'conceded', or 'deadlock') and a clear final verdict."
                    + _format_open_objections_hint(open_objections)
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

        snapshot = self.get_status(norm_room, include_messages=True)
        blind_locked = _is_blind_locked(
            bool(snapshot.get("blind_opening")),
            snapshot["status"],
            snapshot["participants"],
            snapshot["messages"],
        )
        telemetry = compute_waiting_telemetry(snapshot, norm_room, norm_me, blind_locked=blind_locked)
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

    def _check_ro_wakeup(self, ro_conn: sqlite3.Connection, norm_room: str, norm_me: str) -> bool:
        room = ro_conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
        if room is None:
            raise RoomNotFoundError(f"Room '{norm_room}' does not exist. Call join_duel first.")
        participant = ro_conn.execute(
            "SELECT last_read_seq FROM participants WHERE room_id = ? AND participant_id = ?",
            (norm_room, norm_me),
        ).fetchone()
        if participant is None:
            raise ValueError(f"Participant '{norm_me}' has not joined room '{norm_room}'.")

        if room["status"] == "concluded":
            return True

        blind_enabled = bool(int(_row_get(room, "blind_opening", 0) or 0))
        if blind_enabled:
            participants = self._fetch_participants(ro_conn, norm_room)
            messages = self._fetch_messages(ro_conn, norm_room)
            if _is_blind_locked(True, room["status"], participants, messages):
                return False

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

            all_msgs = self._fetch_messages(conn, norm_room)
            participants = self._fetch_participants(conn, norm_room)
            blind_enabled = bool(int(_row_get(room, "blind_opening", 0) or 0))
            blind_locked = _is_blind_locked(blind_enabled, room["status"], participants, all_msgs)

            if room["status"] == "concluded":
                cursor = int(participant["last_read_seq"])
                unread = [m for m in all_msgs if m["seq"] > cursor and m["sender"] != norm_me]
                if unread:
                    conn.execute(
                        "UPDATE participants SET last_read_seq = MAX(last_read_seq, ?) WHERE room_id = ? AND participant_id = ?",
                        (max(m["seq"] for m in unread), norm_room, norm_me),
                    )
                conn.execute("COMMIT")
                payload = self._concluded_payload(room, norm_me, all_msgs)
                payload["new_messages"] = unread
                return payload

            if blind_locked:
                conn.execute("COMMIT")
                return None

            cursor = int(participant["last_read_seq"])
            unread = [m for m in all_msgs if m["seq"] > cursor and m["sender"] != norm_me]
            if unread:
                my_r1_exists = any(m["sender"] == norm_me and int(m["round"]) == 1 for m in all_msgs)
                blind_unlocked_now = blind_enabled and my_r1_exists and any(int(m["round"]) == 1 for m in unread)
                latest_seq = max(m["seq"] for m in unread)
                conn.execute(
                    "UPDATE participants SET last_read_seq = MAX(last_read_seq, ?) WHERE room_id = ? AND participant_id = ?",
                    (latest_seq, norm_room, norm_me),
                )
                participant_ids = [p["participant_id"] for p in participants]
                sender_counts = self._fetch_sender_counts(conn, norm_room)
                max_rounds = int(room["max_rounds"])
                my_turns = sender_counts.get(norm_me, 0)
                current_round = max(sender_counts.values(), default=1)
                limit_hit = self._all_participants_reached_limit(participant_ids, sender_counts, max_rounds)
                open_objections = build_objection_ledger(all_msgs)["unresolved"]
                conn.execute("COMMIT")
                resp: dict[str, Any] = {
                    "status": "ROUND_LIMIT_REACHED" if limit_hit else "PEER_REPLIED",
                    "room_id": norm_room,
                    "participant_id": norm_me,
                    "round": current_round,
                    "max_rounds": max_rounds,
                    "your_turns_used": my_turns,
                    "your_turns_remaining": max(0, max_rounds - my_turns),
                    "round_limit_reached": limit_hit,
                    "new_messages": unread,
                    "open_objections": open_objections,
                    "next_action": (
                        ("Blind opening unlocked! Both Round 1 statements are now visible. " if blind_unlocked_now else "")
                        + self._reply_guidance(my_turns, max_rounds, limit_hit, open_objections)
                    ),
                }
                if blind_unlocked_now:
                    resp["blind_unlocked"] = True
                return resp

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
        changed_mind_because: str = "",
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
        clean_reason = (changed_mind_because or "").strip()[:600]
        if norm_outcome == "conceded" and not clean_reason:
            raise ValueError(
                "When outcome is 'conceded', provide 'changed_mind_because' explaining the concrete counterexample or evidence."
            )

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
            addenda: list[dict[str, Any]] = json.loads(_row_get(room, "addenda_json", "[]") or "[]")

            if not already_concluded:
                transcript_path = room["transcript_path"] or str(allocate_transcript_path(self.transcripts_dir, norm_room))
                conn.execute(
                    """
                    UPDATE rooms
                    SET status = 'concluded',
                        concluded_by = ?,
                        outcome = ?,
                        verdict = ?,
                        concluded_reason = ?,
                        transcript_path = ?,
                        updated_at = ?,
                        revision = revision + 1
                    WHERE room_id = ?
                    """,
                    (norm_me, norm_outcome, clean_verdict, clean_reason, transcript_path, now, norm_room),
                )
            else:
                transcript_path = room["transcript_path"] or str(allocate_transcript_path(self.transcripts_dir, norm_room))
                already_has_sender = any(a.get("participant_id") == norm_me for a in addenda)
                if norm_me != room["concluded_by"] and not already_has_sender:
                    entry: dict[str, Any] = {
                        "participant_id": norm_me,
                        "outcome": norm_outcome,
                        "verdict": clean_verdict,
                        "recorded_at": now,
                    }
                    if clean_reason:
                        entry["changed_mind_because"] = clean_reason
                    addenda.append(entry)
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
            "changed_mind_because": latest["changed_mind_because"],
            "addenda": latest["addenda"],
            "total_messages": latest["total_messages"],
            "transcript_path": str(out_path),
            "next_action": (
                "The duel is concluded and the Markdown transcript has been saved. "
                "Stop calling duel tools and present the final verdict and any remaining disagreements to the user."
            ),
        }

    def get_status(
        self,
        room_id: str,
        include_messages: bool = True,
        *,
        redact_sealed: bool = False,
    ) -> dict[str, Any]:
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

        blind_enabled = bool(int(_row_get(room, "blind_opening", 0) or 0))
        blind_locked = _is_blind_locked(blind_enabled, room["status"], participants, messages) if include_messages else False
        if redact_sealed and blind_locked:
            messages = [_seal_message(m) if int(m["round"]) == 1 else m for m in messages]

        current_round = max(sender_counts.values(), default=0)
        data: dict[str, Any] = {
            "room_id": room["room_id"],
            "topic": room["topic"],
            "locale": _row_get(room, "locale", ""),
            "status": room["status"],
            "current_round": current_round,
            "max_rounds": room["max_rounds"],
            "blind_opening": blind_enabled,
            "blind_locked": blind_locked,
            "total_messages": total_messages,
            "participants": participants,
            "concluded_by": room["concluded_by"],
            "outcome": room["outcome"],
            "verdict": room["verdict"],
            "changed_mind_because": str(_row_get(room, "concluded_reason", "") or ""),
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
                        "locale": _row_get(room, "locale", ""),
                        "status": room["status"],
                        "max_rounds": room["max_rounds"],
                        "blind_opening": bool(int(_row_get(room, "blind_opening", 0) or 0)),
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
        """Return a self-contained, localized snapshot for MCP Apps and the CLI watch viewer."""
        rooms = self.list_rooms(limit=30)
        selected_id: str | None = None

        if room_id and room_id.strip():
            selected_id = normalize_room_id(room_id)
        elif rooms:
            live_rooms = [r for r in rooms if r["status"] in ("active", "open")]
            selected_id = (live_rooms[0] if live_rooms else rooms[0])["room_id"]

        if selected_id is None:
            return _empty_overview(locale=locale, host_locale=host_locale)

        status = self.get_status(selected_id, include_messages=True)
        raw_messages: list[dict[str, Any]] = list(status["messages"])
        participants: list[dict[str, Any]] = [dict(p) for p in status["participants"]]
        addenda: list[dict[str, Any]] = list(status["addenda"])

        blind_locked = _is_blind_locked(bool(status.get("blind_opening")), status["status"], participants, raw_messages)
        visible_messages = [_seal_message(m) if (blind_locked and int(m["round"]) == 1) else m for m in raw_messages]

        resolved = resolve_locale(
            explicit_locale=locale,
            room_locale=status.get("locale"),
            host_locale=host_locale,
            sample_texts=sample_room_texts(status, participants, visible_messages),
        )
        ui_strings = get_ui_strings(resolved)
        enriched_participants = enrich_participants_live_state(
            status,
            participants,
            visible_messages,
            blind_locked=blind_locked,
        )
        ledger = build_objection_ledger(visible_messages)
        markdown = (
            render_transcript_markdown(status, enriched_participants, visible_messages, addenda, locale=resolved)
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
            "blind_opening": bool(status.get("blind_opening")),
            "blind_locked": blind_locked,
            "total_messages": status["total_messages"],
            "concluded_by": status["concluded_by"],
            "outcome": status["outcome"],
            "verdict": status["verdict"],
            "changed_mind_because": status["changed_mind_because"],
            "transcript_path": status["transcript_path"],
            "revision": status["revision"],
            "created_at": status["created_at"],
            "updated_at": status["updated_at"],
        }

        payload: dict[str, Any] = {
            "room": room_meta,
            "rooms": rooms,
            "participants": enriched_participants,
            "messages": visible_messages,
            "addenda": addenda,
            "ledger": ledger,
            "markdown": markdown,
            "truncated": False,
            "resolved_locale": resolved,
            "available_locales": list(AVAILABLE_LOCALES),
            "ui_strings": ui_strings,
            "server_time": utc_now_iso(),
        }

        if max_payload_bytes > 0:
            encoded_size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            if encoded_size > max_payload_bytes:
                payload["truncated"] = True
                if payload["markdown"]:
                    md_budget = min(120_000, max(1000, max_payload_bytes // 3))
                    old_md_bytes = len(json.dumps(payload["markdown"], ensure_ascii=False).encode("utf-8"))
                    payload["markdown"] = tail_utf8_bytes(payload["markdown"], md_budget)
                    new_md_bytes = len(json.dumps(payload["markdown"], ensure_ascii=False).encode("utf-8"))
                    encoded_size -= old_md_bytes - new_md_bytes

                trimmed_msgs = [dict(m) for m in visible_messages]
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

                # Also bound ledger size when long objections/agreements push payload past the ceiling.
                if encoded_size > max_payload_bytes:
                    trimmed_ledger: dict[str, Any] = {
                        "items": [],
                        "unresolved": [dict(x) for x in ledger.get("unresolved", [])],
                        "resolved": [dict(x) for x in ledger.get("resolved", [])],
                        "agreements": [dict(x) for x in ledger.get("agreements", [])],
                        "truncated": True,
                    }
                    payload["ledger"] = trimmed_ledger
                    for bucket in ("unresolved", "resolved", "agreements"):
                        for item in trimmed_ledger[bucket]:
                            if len(item.get("text", "")) > 240:
                                item["text"] = item["text"][:240] + "..."
                            if len(item.get("note", "")) > 160:
                                item["note"] = item["note"][:160] + "..."
                    encoded_size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

                    for bucket in ("agreements", "resolved", "unresolved"):
                        while trimmed_ledger[bucket] and encoded_size > max_payload_bytes:
                            removed = trimmed_ledger[bucket].pop()
                            encoded_size -= len(json.dumps(removed, ensure_ascii=False).encode("utf-8")) + 1
                    trimmed_ledger["items"] = trimmed_ledger["unresolved"] + trimmed_ledger["resolved"]

                # If oversized objections/agreements inside retained messages still exceed budget, trim them too.
                if encoded_size > max_payload_bytes:
                    for msg in trimmed_msgs:
                        if msg.get("agreements"):
                            msg["agreements"] = []
                        if msg.get("objections"):
                            msg["objections"] = []
                        if msg.get("objection_items"):
                            msg["objection_items"] = []
                        if msg.get("addressed_objections"):
                            msg["addressed_objections"] = []
                    encoded_size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

                while len(trimmed_msgs) > 4 and encoded_size > max_payload_bytes:
                    removed = trimmed_msgs.pop(0)
                    encoded_size -= len(json.dumps(removed, ensure_ascii=False).encode("utf-8")) + 1

                while len(trimmed_msgs) > 4 and len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > max_payload_bytes:
                    trimmed_msgs.pop(0)

                # Last-resort exact trim on ledger buckets to guarantee payload stays within budget.
                if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > max_payload_bytes:
                    led = payload["ledger"]
                    for bucket in ("agreements", "resolved", "unresolved"):
                        while led[bucket] and len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > max_payload_bytes:
                            led[bucket].pop()
                    led["items"] = led["unresolved"] + led["resolved"]
                    led["truncated"] = True

        return payload

    def _transcript_lock_path(self) -> Path:
        # Bind the advisory lock to transcripts_dir so multiple DBs sharing one output directory serialize cleanly.
        return self.transcripts_dir / ".transcript.lock"

    def _write_latest_transcript(self, norm_room: str, locale: str | None = None) -> tuple[dict[str, Any], Path]:
        if self.readonly:
            raise ValueError("Cannot write transcript from a readonly DuelStore.")
        with _TRANSCRIPT_WRITE_LOCK, cross_process_lock(self._transcript_lock_path()):
            latest = self.get_status(norm_room, include_messages=True)
            if not latest.get("transcript_path"):
                raise ValueError(f"Room '{norm_room}' has no allocated transcript_path.")
            out_path = Path(latest["transcript_path"])
            atomic_write_text(
                out_path,
                render_transcript_markdown(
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
                allocated = str(allocate_transcript_path(self.transcripts_dir, room["room_id"]))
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

    def _unlink_transcript_if_owned(self, transcript_path: str | None) -> bool:
        if not transcript_path:
            return False
        with _TRANSCRIPT_WRITE_LOCK, cross_process_lock(self._transcript_lock_path()):
            try:
                candidate = Path(transcript_path).resolve()
                root = self.transcripts_dir.resolve()
                candidate.relative_to(root)
                if candidate.exists() and candidate.is_file():
                    candidate.unlink()
                    return True
            except (ValueError, OSError):
                return False
            return False

    def delete_room(self, room_id: str, *, delete_transcript: bool = False) -> dict[str, Any]:
        if self.readonly:
            raise ValueError("Cannot delete rooms from a readonly DuelStore.")
        norm_room = normalize_room_id(room_id)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT transcript_path FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
            if row is None:
                raise RoomNotFoundError(f"Room '{norm_room}' does not exist.")
            tr_path = row["transcript_path"]
            conn.execute("DELETE FROM rooms WHERE room_id = ?", (norm_room,))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        removed_file = self._unlink_transcript_if_owned(tr_path) if delete_transcript else False
        return {
            "room_id": norm_room,
            "deleted": True,
            "transcript_deleted": removed_file,
        }

    def prune_rooms(
        self,
        older_than_days: int = 30,
        *,
        include_active: bool = False,
        delete_transcripts: bool = False,
        vacuum: bool = False,
    ) -> dict[str, Any]:
        if self.readonly:
            raise ValueError("Cannot prune rooms from a readonly DuelStore.")
        days = max(0, int(older_than_days))
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        removed_ids: list[str] = []
        tr_paths: list[str | None] = []

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if include_active:
                rows = conn.execute(
                    "SELECT room_id, transcript_path FROM rooms WHERE updated_at <= ?",
                    (cutoff,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT room_id, transcript_path FROM rooms WHERE status = 'concluded' AND updated_at <= ?",
                    (cutoff,),
                ).fetchall()
            for r in rows:
                removed_ids.append(str(r["room_id"]))
                tr_paths.append(r["transcript_path"])
                conn.execute("DELETE FROM rooms WHERE room_id = ?", (r["room_id"],))
            conn.execute("COMMIT")
            if vacuum:
                conn.execute("VACUUM;")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

        deleted_files = 0
        if delete_transcripts:
            for p in tr_paths:
                if self._unlink_transcript_if_owned(p):
                    deleted_files += 1

        return {
            "cutoff": cutoff,
            "deleted_rooms": removed_ids,
            "deleted_count": len(removed_ids),
            "transcripts_deleted": deleted_files,
            "vacuumed": bool(vacuum),
        }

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
            "SELECT * FROM messages WHERE room_id = ? ORDER BY seq ASC",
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
            "SELECT * FROM messages WHERE room_id = ? AND seq > ? AND sender != ? ORDER BY seq ASC",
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
            "agreements": json.loads(_row_get(row, "agreements_json", "[]") or "[]"),
            "objections": json.loads(_row_get(row, "objections_json", "[]") or "[]"),
            "objection_items": json.loads(_row_get(row, "objection_items_json", "[]") or "[]"),
            "addressed_objections": json.loads(_row_get(row, "addressed_objections_json", "[]") or "[]"),
            "changed_mind_because": str(_row_get(row, "changed_mind_because", "") or ""),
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
            "changed_mind_because": str(_row_get(room, "concluded_reason", "") or ""),
            "addenda": json.loads(_row_get(room, "addenda_json", "[]") or "[]"),
            "total_messages": len(messages),
            "transcript_path": room["transcript_path"],
            "next_action": (
                "The duel has concluded. Stop looping and summarize the verdict, agreed points, "
                "and any unresolved disagreements clearly for the user."
            ),
        }

    @staticmethod
    def _reply_guidance(
        my_turns_used: int,
        max_rounds: int,
        round_limit_reached: bool,
        open_objections: list[dict[str, Any]] | None = None,
    ) -> str:
        hint = _format_open_objections_hint(open_objections or [])
        if round_limit_reached:
            return (
                f"Final round ({max_rounds}/{max_rounds}) completed by all participants! "
                "Do not open another round. Evaluate your peer's closing argument and call conclude_duel "
                "with outcome='consensus', 'conceded', or 'deadlock' plus a clear final verdict."
                + hint
            )
        remaining = max(0, max_rounds - my_turns_used)
        if remaining == 0:
            return (
                f"You have used all {my_turns_used}/{max_rounds} of your turns. "
                "Evaluate your peer's reply and call conclude_duel (or wait_for_peer if your peer still has a turn left)."
                + hint
            )
        return (
            f"Your turns used: {my_turns_used}/{max_rounds} ({remaining} turn(s) remaining for you). "
            "Evaluate the peer's argument rigorously using your own conversation context and facts—do NOT blindly agree or blend incompatible designs just to be polite. "
            "If genuinely persuaded or agreed, call conclude_duel (or set stance_tag='concession' with changed_mind_because); "
            "otherwise call send_and_wait with explicit agreements and concrete objections."
            + hint
        )
