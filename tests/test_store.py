"""Unit tests for DuelStore concurrency, turn-taking, round limits, and transcript export."""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chat_duel_mcp.store import DuelStore


class DuelStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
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

    def test_ping_pong_wait_and_conclude_with_chinese_transcript(self) -> None:
        a = self.store.join_room("zh-1", participant_id="window-a", topic="缓存方案选型", max_rounds=3)
        b = self.store.join_room("zh-1", participant_id="window-b", stance="坚持 Redis")
        aid = a["assigned_participant_id"]
        bid = b["assigned_participant_id"]

        b_results: list[dict] = []

        def run_b() -> None:
            first = self.store.wait_for_peer("zh-1", bid, wait_seconds=5)
            b_results.append(first)
            second = self.store.send_and_wait(
                "zh-1",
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
            "zh-1",
            aid,
            message="我建议直接用纯内存 dict，代码最少。",
            stance_tag="opening",
            wait_seconds=5,
        )
        self.assertEqual(a_reply["status"], "PEER_REPLIED")
        self.assertEqual(len(a_reply["new_messages"]), 1)
        self.assertIn("SQLite WAL", a_reply["new_messages"][0]["content"])

        verdict = self.store.conclude_room(
            "zh-1",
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
        self.assertIn("缓存方案选型", text)
        self.assertIn("SQLite WAL", text)
        self.assertIn("Accepted points", text)
        self.assertIn("Unresolved objections", text)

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

    def test_round_limit_circuit_breaker_and_reset(self) -> None:
        self.store.join_room("cap", participant_id="a", max_rounds=1)
        self.store.join_room("cap", participant_id="b")

        # Turn 1 (a) -> timeout quickly so we can drive turn 2 sequentially
        res_a = self.store.send_and_wait("cap", "a", "Round 1 A", wait_seconds=1)
        self.assertEqual(res_a["status"], "PEER_THINKING")

        # Turn 2 (b) reads A then posts closing message (seq=2 == max_rounds*2)
        seen_by_b = self.store.wait_for_peer("cap", "b", wait_seconds=1)
        self.assertEqual(seen_by_b["status"], "PEER_REPLIED")

        res_b = self.store.send_and_wait("cap", "b", "Round 1 B", wait_seconds=2)
        self.assertEqual(res_b["status"], "ROUND_LIMIT_REACHED")
        self.assertTrue(res_b["round_limit_reached"])

        self.store.conclude_room("cap", "b", outcome="deadlock", verdict="Split on trade-off.")

        # Reset allows clean reuse of the same room_id.
        fresh = self.store.join_room("cap", participant_id="a", reset=True, topic="New debate")
        self.assertTrue(fresh["created_new_room"])
        self.assertEqual(fresh["existing_messages"], [])
        self.assertEqual(fresh["room_status"], "open")


if __name__ == "__main__":
    unittest.main()
