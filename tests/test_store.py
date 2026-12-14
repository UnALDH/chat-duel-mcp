"""Unit & regression tests for DuelStore (V1.1): concurrency, late-join cursor sync,
per-sender round limits, closing addenda, schema migration, Unicode rooms, and auto-archiving.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chat_duel_mcp.store import DuelStore, normalize_room_id


class DuelStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.root = root
        self.store = DuelStore(db_path=root / "duels.db", transcripts_dir=root / "transcripts")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_auto_disambiguates_duplicate_participant_names(self) -> None:
        r1 = self.store.join_room("room-1", participant_id="antigravity", stance="Use SQLite")
        r2 = self.store.join_room("room-1", participant_id="antigravity", stance="Use Postgres")
        self.assertEqual(r1["assigned_participant_id"], "antigravity")
        self.assertEqual(r2["assigned_participant_id"], "antigravity-2")
        self.assertEqual(r2["room_status"], "active")

    def test_auto_seat_assignment(self) -> None:
        r1 = self.store.join_room("auto-room", client_label="antigravity")
        r2 = self.store.join_room("auto-room", client_label="codex")
        self.assertEqual(r1["assigned_participant_id"], "antigravity-a")
        self.assertEqual(r2["assigned_participant_id"], "codex-a")

    def test_late_joiner_and_rejoin_sync_cursor_no_stale_wakeup(self) -> None:
        """P0-2: Late joiner receives existing_messages and must NOT falsely wake up on stale seq=1."""
        self.store.join_room("late-join", participant_id="a", max_rounds=3)
        # A posts seq=1 before B joins (timeout quickly)
        r_a = self.store.send_and_wait("late-join", "a", "Opening from A", stance_tag="opening", wait_seconds=1)
        self.assertEqual(r_a["status"], "PEER_THINKING")

        # B joins AFTER seq=1 already exists
        jb = self.store.join_room("late-join", participant_id="b")
        self.assertEqual(len(jb["existing_messages"]), 1)
        b_info = [p for p in jb["participants"] if p["participant_id"] == "b"][0]
        self.assertEqual(b_info["last_read_seq"], 1)

        # B responds; because cursor synced to 1, B must wait for A's NEXT reply (not return stale seq=1).
        t0 = time.monotonic()
        r_b = self.store.send_and_wait("late-join", "b", "Rebuttal from B", stance_tag="rebuttal", wait_seconds=1)
        elapsed = time.monotonic() - t0
        self.assertEqual(r_b["status"], "PEER_THINKING")
        self.assertGreaterEqual(elapsed, 0.8)

        # Now A rejoins (rejoin=True): cursor must sync to seq=2 so A doesn't get stale seq=2 on next send.
        ja_rejoin = self.store.join_room("late-join", participant_id="a", rejoin=True)
        a_info = [p for p in ja_rejoin["participants"] if p["participant_id"] == "a"][0]
        self.assertEqual(a_info["last_read_seq"], 2)
        r_a2 = self.store.send_and_wait("late-join", "a", "Round 2 from A", wait_seconds=1)
        self.assertEqual(r_a2["status"], "PEER_THINKING")

    def test_ping_pong_wait_and_conclude_with_chinese_transcript(self) -> None:
        a = self.store.join_room("架构评审", participant_id="window-a", topic="缓存方案选型", max_rounds=3)
        b = self.store.join_room("架构评审", participant_id="window-b", stance="坚持 Redis")
        aid = a["assigned_participant_id"]
        bid = b["assigned_participant_id"]

        b_results: list[dict] = []

        def run_b() -> None:
            first = self.store.wait_for_peer("架构评审", bid, wait_seconds=5)
            b_results.append(first)
            second = self.store.send_and_wait(
                "架构评审",
                bid,
                message="本地内存缓存无法跨进程共享，所以我坚持用 SQLite WAL 或 Redis。",
                stance_tag="rebuttal",
                agreements=["确实要避免过度引入外部运维依赖"],
                objections=["纯进程内 dict 在多窗口场景下完全不可共享"],
                wait_seconds=5,
            )
            b_results.append(second)

        t = threading.Thread(target=run_b)
        t.start()
        time.sleep(0.15)

        a_reply = self.store.send_and_wait(
            "架构评审",
            aid,
            message="我建议直接用纯内存 dict，代码最少。",
            stance_tag="opening",
            wait_seconds=5,
        )
        self.assertEqual(a_reply["status"], "PEER_REPLIED")
        self.assertEqual(len(a_reply["new_messages"]), 1)
        self.assertIn("SQLite WAL", a_reply["new_messages"][0]["content"])

        verdict = self.store.conclude_room(
            "架构评审",
            aid,
            outcome="conceded",
            verdict="同意改用零依赖 SQLite WAL：既免去外部 Redis 运维，又能跨进程共享状态。",
        )
        t.join(timeout=5)
        self.assertFalse(t.is_alive())

        self.assertEqual(verdict["status"], "CONCLUDED")
        self.assertEqual(b_results[0]["status"], "PEER_REPLIED")
        self.assertEqual(b_results[1]["status"], "CONCLUDED")

        transcript_file = Path(verdict["transcript_path"])
        self.assertTrue(transcript_file.exists())
        text = transcript_file.read_text(encoding="utf-8")
        self.assertIn("架构评审", text)
        self.assertIn("缓存方案选型", text)
        self.assertIn("SQLite WAL", text)

    def test_simultaneous_opening_does_not_deadlock(self) -> None:
        self.store.join_room("race", participant_id="a")
        self.store.join_room("race", participant_id="b")

        results: dict[str, dict] = {}

        def send_a() -> None:
            results["a"] = self.store.send_and_wait("race", "a", "Proposal A", stance_tag="opening", wait_seconds=3)

        def send_b() -> None:
            time.sleep(0.05)
            results["b"] = self.store.send_and_wait("race", "b", "Proposal B", stance_tag="opening", wait_seconds=3)

        ta = threading.Thread(target=send_a)
        tb = threading.Thread(target=send_b)
        ta.start()
        tb.start()
        ta.join(timeout=5)
        tb.join(timeout=5)

        self.assertEqual(results["a"]["status"], "PEER_REPLIED")
        self.assertEqual(results["b"]["status"], "PEER_REPLIED")
        self.assertEqual(results["a"]["new_messages"][0]["content"], "Proposal B")
        self.assertEqual(results["b"]["new_messages"][0]["content"], "Proposal A")

    def test_per_sender_hard_round_limit_and_final_turn_wait(self) -> None:
        """P0-5: Per-sender hard pre-insert cap; A's final turn still waits for B's final turn."""
        self.store.join_room("cap", participant_id="a", max_rounds=1)
        self.store.join_room("cap", participant_id="b")

        # A sends its 1st (and final) message -> B still has 0/1 turns, so A waits normally.
        res_a = self.store.send_and_wait("cap", "a", "Round 1 A", wait_seconds=1)
        self.assertEqual(res_a["status"], "PEER_THINKING")

        # If A tries to send a 2nd message over max_rounds=1 -> blocked BEFORE insert!
        over_a = self.store.send_and_wait("cap", "a", "Illegal extra message from A", wait_seconds=1)
        self.assertEqual(over_a["status"], "ROUND_LIMIT_REACHED")
        self.assertTrue(over_a["rejected_over_limit"])
        self.assertFalse(over_a["all_participants_finished"])
        self.assertEqual(self.store.get_status("cap")["total_messages"], 1)

        # B reads A and posts its 1st (and final) closing message -> all participants finished!
        seen_by_b = self.store.wait_for_peer("cap", "b", wait_seconds=1)
        self.assertEqual(seen_by_b["status"], "PEER_REPLIED")
        res_b = self.store.send_and_wait("cap", "b", "Round 1 B", wait_seconds=2)
        self.assertEqual(res_b["status"], "ROUND_LIMIT_REACHED")
        self.assertTrue(res_b["round_limit_reached"])

        # Outsider cannot conclude the room.
        with self.assertRaises(ValueError):
            self.store.conclude_room("cap", "outsider", outcome="deadlock", verdict="Should fail")

        # Both B and A conclude concurrently/sequentially -> A's verdict is recorded as Peer Closing Addendum in-place!
        c1 = self.store.conclude_room("cap", "b", outcome="deadlock", verdict="B's verdict: split on trade-off.")
        self.assertFalse(c1["already_concluded"])
        c2 = self.store.conclude_room("cap", "a", outcome="consensus", verdict="A's closing note: prefer Option 1.")
        self.assertTrue(c2["already_concluded"])
        self.assertTrue(c2["addendum_recorded"])
        self.assertEqual(c1["transcript_path"], c2["transcript_path"])

        md_text = Path(c1["transcript_path"]).read_text(encoding="utf-8")
        self.assertIn("B's verdict: split on trade-off.", md_text)
        self.assertIn("Peer Closing Addendum", md_text)
        self.assertIn("A's closing note: prefer Option 1.", md_text)

    def test_reset_auto_archives_non_empty_active_room(self) -> None:
        """P1-2: reset=True exports non-empty room before clearing so history is never lost."""
        self.store.join_room("reusable", participant_id="a", topic="Old topic")
        self.store.send_and_wait("reusable", "a", "Important draft message", wait_seconds=1)

        fresh = self.store.join_room("reusable", participant_id="a", reset=True, topic="New topic")
        self.assertTrue(fresh["created_new_room"])
        self.assertEqual(fresh["existing_messages"], [])
        archived = Path(fresh["archived_previous_transcript"])
        self.assertTrue(archived.exists())
        self.assertIn("Important draft message", archived.read_text(encoding="utf-8"))

    def test_unicode_room_ids_and_windows_reserved_names(self) -> None:
        """P1-2: Distinct Chinese room IDs don't collide; '..' rejected; CON safe filename."""
        self.assertEqual(normalize_room_id("架构评审"), "架构评审")
        self.assertNotEqual(normalize_room_id("v2方案甲"), normalize_room_id("v2方案乙"))
        self.assertEqual(normalize_room_id("v0.2"), "v0.2")

        for bad in ("..", "../secret", "a..b", "   ", "---", "..."):
            with self.assertRaises(ValueError):
                normalize_room_id(bad)

        # Windows reserved device name must be prefixed safely on transcript export.
        self.store.join_room("CON", participant_id="a")
        c = self.store.conclude_room("CON", "a", outcome="consensus", verdict="Reserved name safe.")
        tr_path = Path(c["transcript_path"])
        self.assertTrue(tr_path.exists())
        self.assertIn("room-CON", tr_path.name)

    def test_v01_schema_migration_adds_addenda_json(self) -> None:
        """P0-5: Existing v0.1 SQLite DB without addenda_json migrates cleanly on startup."""
        old_db = self.root / "legacy_v01.db"
        conn = sqlite3.connect(str(old_db))
        conn.executescript(
            """
            CREATE TABLE rooms (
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
            INSERT INTO rooms (room_id, topic, status, max_rounds, created_at, updated_at)
            VALUES ('legacy-1', 'Old room', 'open', 4, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            """
        )
        conn.commit()
        conn.close()

        migrated = DuelStore(db_path=old_db, transcripts_dir=self.root / "legacy_tr")
        status = migrated.get_status("legacy-1")
        self.assertEqual(status["room_id"], "legacy-1")
        self.assertEqual(status["addenda"], [])


if __name__ == "__main__":
    unittest.main()
