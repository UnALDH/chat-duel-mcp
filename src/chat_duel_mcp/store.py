"""SQLite WAL state store, atomic turn-taking, short-blocking wait, and Markdown transcript exporter."""

from __future__ import annotations

import json
import os
import re
import sqlite3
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

VALID_STANCE_TAGS = ("opening", "rebuttal", "proposal", "concession", "final")
VALID_OUTCOMES = ("consensus", "conceded", "deadlock", "max_rounds")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalize_room_id(room_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", (room_id or "").strip()).strip("-")
    if not cleaned:
        raise ValueError("room_id must contain at least one letter or digit.")
    return cleaned[:64]


def normalize_participant_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", (name or "").strip()).strip("-")
    return cleaned[:48]


def _normalize_points(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        return [stripped] if stripped else []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


class DuelStore:
    """Concurrency-safe SQLite WAL store shared across independent MCP server processes."""

    def __init__(self, db_path: str | Path | None = None, transcripts_dir: str | Path | None = None) -> None:
        env_db = os.environ.get("CHAT_DUEL_DB")
        if db_path is not None:
            self.db_path = Path(db_path).expanduser().resolve()
        elif env_db:
            self.db_path = Path(env_db).expanduser().resolve()
        else:
            self.db_path = (DEFAULT_DATA_DIR / "duels.db").resolve()

        env_transcripts = os.environ.get("CHAT_DUEL_TRANSCRIPTS_DIR")
        if transcripts_dir is not None:
            self.transcripts_dir = Path(transcripts_dir).expanduser().resolve()
        elif env_transcripts:
            self.transcripts_dir = Path(env_transcripts).expanduser().resolve()
        else:
            self.transcripts_dir = (self.db_path.parent / "transcripts").resolve()

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.transcripts_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 10000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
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
                    transcript_path TEXT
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

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()

            if existing is not None and reset:
                conn.execute("DELETE FROM rooms WHERE room_id = ?", (norm_room,))
                existing = None

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO rooms (room_id, topic, status, max_rounds, created_at, updated_at)
                    VALUES (?, ?, 'open', ?, ?, ?)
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

            existing_participants = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM participants WHERE room_id = ? ORDER BY joined_at ASC",
                    (norm_room,),
                ).fetchall()
            ]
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

            if assigned_id in existing_ids:
                conn.execute(
                    """
                    UPDATE participants
                    SET stance = CASE WHEN ? != '' THEN ? ELSE stance END,
                        client_label = CASE WHEN ? != '' THEN ? ELSE client_label END,
                        last_seen_at = ?
                    WHERE room_id = ? AND participant_id = ?
                    """,
                    (stance.strip(), stance.strip(), client_label.strip(), client_label.strip(), now, norm_room, assigned_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO participants (room_id, participant_id, client_label, stance, joined_at, last_seen_at, last_read_seq)
                    VALUES (?, ?, ?, ?, ?, ?, 0)
                    """,
                    (norm_room, assigned_id, client_label.strip(), stance.strip(), now, now),
                )

            participants = [
                dict(r)
                for r in conn.execute(
                    "SELECT participant_id, client_label, stance, joined_at, last_seen_at, last_read_seq "
                    "FROM participants WHERE room_id = ? ORDER BY joined_at ASC",
                    (norm_room,),
                ).fetchall()
            ]

            if room_row["status"] == "open" and len(participants) >= 2:
                conn.execute("UPDATE rooms SET status = 'active', updated_at = ? WHERE room_id = ?", (now, norm_room))
                room_row = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()

            messages = self._fetch_messages(conn, norm_room)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        is_concluded = room_row["status"] == "concluded"
        if is_concluded:
            next_action = (
                f"Room '{norm_room}' is already concluded ({room_row['outcome']}). "
                "Call join_duel with reset=true to start a fresh duel in this room, or pick a new room_id."
            )
        elif messages:
            next_action = (
                f"You joined as '{assigned_id}'. There are already {len(messages)} message(s) in the room. "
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

        return {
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
            "transcript_path": room_row["transcript_path"],
            "next_action": next_action,
        }

    def send_and_wait(
        self,
        room_id: str,
        participant_id: str,
        message: str,
        stance_tag: str = "rebuttal",
        agreements: list[str] | str | None = None,
        objections: list[str] | str | None = None,
        wait_seconds: int = DEFAULT_WAIT_SECONDS,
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

            # Check whether unread peer messages already arrived right before we posted (handles simultaneous opening cleanly).
            prev_cursor = int(participant["last_read_seq"])
            unread_before_send = self._fetch_unread_peer_messages(conn, norm_room, norm_sender, prev_cursor)

            peer_count = max(
                2,
                conn.execute("SELECT COUNT(*) FROM participants WHERE room_id = ?", (norm_room,)).fetchone()[0],
            )
            max_rounds = int(room["max_rounds"])
            max_messages = max_rounds * peer_count

            last_seq_row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM messages WHERE room_id = ?",
                (norm_room,),
            ).fetchone()
            new_seq = int(last_seq_row["max_seq"]) + 1
            round_num = ((new_seq - 1) // peer_count) + 1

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

        # If a peer posted right before us (simultaneous turn), return those messages immediately so nobody deadlocks!
        if unread_before_send:
            return {
                "status": "PEER_REPLIED",
                "room_id": norm_room,
                "participant_id": norm_sender,
                "sent": sent_meta,
                "round": round_num,
                "max_rounds": max_rounds,
                "round_limit_reached": new_seq >= max_messages,
                "new_messages": unread_before_send,
                "next_action": self._reply_guidance(round_num, max_rounds, new_seq >= max_messages),
            }

        # Hard circuit breaker: if this message completes the final allowed round, do not block forever.
        if new_seq >= max_messages:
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
                    f"Final round ({round_num}/{max_rounds}) is now complete. "
                    "Call conclude_duel now with an honest outcome ('consensus', 'conceded', or 'deadlock') and a clear final verdict."
                ),
            }

        # Otherwise block briefly waiting for the peer's reply (or conclusion).
        wait_result = self.wait_for_peer(norm_room, norm_sender, wait_seconds=wait_seconds)
        wait_result["sent"] = sent_meta
        return wait_result

    def wait_for_peer(
        self,
        room_id: str,
        participant_id: str,
        wait_seconds: int = DEFAULT_WAIT_SECONDS,
    ) -> dict[str, Any]:
        norm_room = normalize_room_id(room_id)
        norm_me = normalize_participant_name(participant_id)
        if not norm_me:
            raise ValueError("participant_id is required.")

        clamped_wait = max(MIN_WAIT_SECONDS, min(int(wait_seconds), MAX_WAIT_SECONDS))
        deadline = time.monotonic() + clamped_wait

        while True:
            result = self._poll_once(norm_room, norm_me)
            if result is not None:
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(POLL_INTERVAL_SECONDS, remaining))

        # Timed out cleanly without erroring — return PEER_THINKING so the caller can retry safely.
        snapshot = self.get_status(norm_room)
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

    def _poll_once(self, norm_room: str, norm_me: str) -> dict[str, Any] | None:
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
                    "UPDATE participants SET last_read_seq = ? WHERE room_id = ? AND participant_id = ?",
                    (max(cursor, latest_seq), norm_room, norm_me),
                )

            if room["status"] == "concluded":
                all_msgs = self._fetch_messages(conn, norm_room)
                conn.execute("COMMIT")
                payload = self._concluded_payload(room, norm_me, all_msgs)
                payload["new_messages"] = unread
                return payload

            if unread:
                peer_count = max(
                    2,
                    conn.execute("SELECT COUNT(*) FROM participants WHERE room_id = ?", (norm_room,)).fetchone()[0],
                )
                max_rounds = int(room["max_rounds"])
                max_messages = max_rounds * peer_count
                latest_seq = max(m["seq"] for m in unread)
                current_round = ((latest_seq - 1) // peer_count) + 1
                limit_hit = latest_seq >= max_messages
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
        norm_outcome = (outcome or "consensus").strip().lower()
        if norm_outcome not in VALID_OUTCOMES:
            raise ValueError(f"outcome must be one of: {', '.join(VALID_OUTCOMES)}")
        clean_verdict = (verdict or "").strip()
        if not clean_verdict:
            raise ValueError("verdict must not be empty.")

        now = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
            if room is None:
                raise ValueError(f"Room '{norm_room}' does not exist.")

            already_concluded = room["status"] == "concluded"
            if not already_concluded:
                conn.execute(
                    """
                    UPDATE rooms
                    SET status = 'concluded',
                        concluded_by = ?,
                        outcome = ?,
                        verdict = ?,
                        updated_at = ?
                    WHERE room_id = ?
                    """,
                    (norm_me or "unknown", norm_outcome, clean_verdict, now, norm_room),
                )

            room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
            participants = [
                dict(r)
                for r in conn.execute(
                    "SELECT participant_id, client_label, stance, joined_at, last_seen_at "
                    "FROM participants WHERE room_id = ? ORDER BY joined_at ASC",
                    (norm_room,),
                ).fetchall()
            ]
            messages = self._fetch_messages(conn, norm_room)

            transcript_path = room["transcript_path"]
            if not transcript_path or not Path(transcript_path).exists():
                transcript_path = str(self._write_transcript_file(dict(room), participants, messages))
                conn.execute(
                    "UPDATE rooms SET transcript_path = ? WHERE room_id = ?",
                    (transcript_path, norm_room),
                )
                room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()

            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        return {
            "status": "CONCLUDED",
            "already_concluded": already_concluded,
            "room_id": norm_room,
            "concluded_by": room["concluded_by"],
            "outcome": room["outcome"],
            "verdict": room["verdict"],
            "total_messages": len(messages),
            "transcript_path": room["transcript_path"],
            "next_action": (
                "The duel is concluded and the Markdown transcript has been saved. "
                "Stop calling duel tools and present the final verdict and any remaining disagreements to the user."
            ),
        }

    def get_status(self, room_id: str, include_messages: bool = True) -> dict[str, Any]:
        norm_room = normalize_room_id(room_id)
        conn = self._connect()
        try:
            room = conn.execute("SELECT * FROM rooms WHERE room_id = ?", (norm_room,)).fetchone()
            if room is None:
                raise ValueError(f"Room '{norm_room}' does not exist.")
            participants = [
                dict(r)
                for r in conn.execute(
                    "SELECT participant_id, client_label, stance, joined_at, last_seen_at, last_read_seq "
                    "FROM participants WHERE room_id = ? ORDER BY joined_at ASC",
                    (norm_room,),
                ).fetchall()
            ]
            messages = self._fetch_messages(conn, norm_room)
        finally:
            conn.close()

        peer_count = max(2, len(participants))
        latest_seq = messages[-1]["seq"] if messages else 0
        current_round = ((latest_seq - 1) // peer_count) + 1 if latest_seq else 0

        data: dict[str, Any] = {
            "room_id": room["room_id"],
            "topic": room["topic"],
            "status": room["status"],
            "current_round": current_round,
            "max_rounds": room["max_rounds"],
            "total_messages": len(messages),
            "participants": participants,
            "concluded_by": room["concluded_by"],
            "outcome": room["outcome"],
            "verdict": room["verdict"],
            "transcript_path": room["transcript_path"],
            "created_at": room["created_at"],
            "updated_at": room["updated_at"],
        }
        if include_messages:
            data["messages"] = messages
        return data

    def list_rooms(self, limit: int = 20, status_filter: str | None = None) -> list[dict[str, Any]]:
        clamped_limit = max(1, min(int(limit), 100))
        conn = self._connect()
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
        path = self._write_transcript_file(status, status["participants"], status["messages"])
        conn = self._connect()
        try:
            conn.execute("UPDATE rooms SET transcript_path = ? WHERE room_id = ?", (str(path), status["room_id"]))
        finally:
            conn.close()
        return path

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
                f"Final round ({current_round}/{max_rounds}) completed! "
                "Do not open another round. Evaluate your peer's closing argument and call conclude_duel "
                "with outcome='consensus', 'conceded', or 'deadlock' plus a clear final verdict."
            )
        remaining = max(0, max_rounds - current_round)
        return (
            f"Round {current_round}/{max_rounds} ({remaining} round(s) remaining). "
            "Evaluate the peer's argument rigorously using your own conversation context and facts—do NOT blindly agree or blend incompatible designs just to be polite. "
            "If genuinely persuaded or agreed, call conclude_duel; otherwise call send_and_wait with explicit agreements and concrete objections."
        )

    def _write_transcript_file(
        self,
        room: dict[str, Any],
        participants: list[dict[str, Any]],
        messages: list[dict[str, Any]],
    ) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{stamp}_{room['room_id']}.md"
        out_path = self.transcripts_dir / filename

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

        out_path.write_text("\n".join(lines), encoding="utf-8")
        return out_path
