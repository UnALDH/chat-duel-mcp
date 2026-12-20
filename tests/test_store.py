"""Unit & regression tests for DuelStore & i18n (V1.2): concurrency, cursor sync,
per-sender remaining turns, closing addenda, schema migrations, Unicode rooms, i18n,
heterogeneous model telemetry, and live overview snapshots.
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

from chat_duel_mcp.i18n import detect_locale_heuristic, resolve_locale
from chat_duel_mcp.store import DuelStore, RoomNotFoundError, normalize_room_id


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

    def test_auto_seat_assignment_and_model_label_preserved_on_rejoin(self) -> None:
        r1 = self.store.join_room("auto-room", client_label="antigravity", model_label="Gemini 4 Neon", locale="zh")
        r2 = self.store.join_room("auto-room", client_label="antigravity", model_label="Hydrogen")
        self.assertEqual(r1["assigned_participant_id"], "antigravity-a")
        self.assertEqual(r2["assigned_participant_id"], "antigravity-b")

        # Rejoin without passing model_label must keep the existing model_label intact.
        rejoined = self.store.join_room("auto-room", participant_id="antigravity-a", rejoin=True)
        a = [p for p in rejoined["participants"] if p["participant_id"] == "antigravity-a"][0]
        self.assertEqual(a["model_label"], "Gemini 4 Neon")
        self.assertEqual(rejoined["locale"], "zh")

    def test_late_joiner_and_rejoin_sync_cursor_no_stale_wakeup(self) -> None:
        self.store.join_room("late-join", participant_id="a", max_rounds=3)
        r_a = self.store.send_and_wait("late-join", "a", "Opening from A", stance_tag="opening", wait_seconds=1)
        self.assertEqual(r_a["status"], "PEER_THINKING")

        jb = self.store.join_room("late-join", participant_id="b")
        self.assertEqual(len(jb["existing_messages"]), 1)
        b_info = [p for p in jb["participants"] if p["participant_id"] == "b"][0]
        self.assertEqual(b_info["last_read_seq"], 1)

        t0 = time.monotonic()
        r_b = self.store.send_and_wait("late-join", "b", "Rebuttal from B", stance_tag="rebuttal", wait_seconds=1)
        self.assertEqual(r_b["status"], "PEER_THINKING")
        self.assertGreaterEqual(time.monotonic() - t0, 0.8)

        ja_rejoin = self.store.join_room("late-join", participant_id="a", rejoin=True)
        a_info = [p for p in ja_rejoin["participants"] if p["participant_id"] == "a"][0]
        self.assertEqual(a_info["last_read_seq"], 2)
        r_a2 = self.store.send_and_wait("late-join", "a", "Round 2 from A", wait_seconds=1)
        self.assertEqual(r_a2["status"], "PEER_THINKING")

    def test_second_speaker_remaining_turns_guidance_is_accurate(self) -> None:
        """V1.1 micro-fix #1: When A sends 2/2, B (at 1/2) must see 1 turn remaining, not 0."""
        self.store.join_room("turns-2", participant_id="a", max_rounds=2)
        self.store.join_room("turns-2", participant_id="b")

        self.store.send_and_wait("turns-2", "a", "A turn 1", wait_seconds=1)
        self.store.wait_for_peer("turns-2", "b", wait_seconds=1)
        self.store.send_and_wait("turns-2", "b", "B turn 1", wait_seconds=1)
        self.store.wait_for_peer("turns-2", "a", wait_seconds=1)
        self.store.send_and_wait("turns-2", "a", "A turn 2 (final)", wait_seconds=1)

        b_wake = self.store.wait_for_peer("turns-2", "b", wait_seconds=1)
        self.assertEqual(b_wake["status"], "PEER_REPLIED")
        self.assertEqual(b_wake["your_turns_used"], 1)
        self.assertEqual(b_wake["your_turns_remaining"], 1)
        self.assertIn("1 turn(s) remaining for you", b_wake["next_action"])

    def test_heterogeneous_model_peer_state_telemetry(self) -> None:
        """V1.2: Verify not_joined -> unread -> thinking (40s recommended) + peer_avg_turn_seconds."""
        self.store.join_room("het-1", participant_id="fast", model_label="Hydrogen", max_rounds=4)
        # 1. Peer not joined yet
        t1 = self.store.send_and_wait("het-1", "fast", "Opening", stance_tag="opening", wait_seconds=1)
        self.assertEqual(t1["status"], "PEER_THINKING")
        self.assertEqual(t1["peer_state"], "not_joined")
        self.assertEqual(t1["recommended_wait_seconds"], 25)

        # 2. Peer joins AFTER message #1 -> cursor synced to 1, meaning peer has READ message #1 and is thinking!
        self.store.join_room("het-1", participant_id="slow", model_label="Gemini 4 Neon")
        t2 = self.store.wait_for_peer("het-1", "fast", wait_seconds=1)
        self.assertEqual(t2["peer_state"], "thinking")
        self.assertEqual(t2["recommended_wait_seconds"], 40)

        # 3. Fast sends another message before slow reads it -> slow's last_read_seq < fast's latest -> unread!
        self.store.send_and_wait("het-1", "fast", "Followup", wait_seconds=1)
        t3 = self.store.wait_for_peer("het-1", "fast", wait_seconds=1)
        self.assertEqual(t3["peer_state"], "unread")
        self.assertEqual(t3["recommended_wait_seconds"], 25)

    def test_localized_transcripts_zh_en_fr_and_i18n_priority(self) -> None:
        self.assertEqual(resolve_locale(explicit_locale="fr-FR", room_locale="zh", host_locale="en"), "fr")
        self.assertEqual(resolve_locale(room_locale="zh-CN", host_locale="en"), "zh")
        self.assertEqual(resolve_locale(host_locale="fr"), "fr")
        self.assertEqual(detect_locale_heuristic(["Bonjour, cette proposition est intéressante pour nous."]), "fr")
        self.assertEqual(detect_locale_heuristic(["我们在 Python 代码里用 SQLite WAL"]), "zh")

        self.store.join_room("架构评审", participant_id="a", model_label="Gemini 4 Neon", locale="zh", topic="缓存方案")
        self.store.join_room("架构评审", participant_id="b", model_label="Hydrogen")
        self.store.send_and_wait("架构评审", "a", "提案内容", stance_tag="opening", agreements=["认同点A"], objections=["反驳点B"], wait_seconds=1)
        verdict = self.store.conclude_room("架构评审", "a", outcome="consensus", verdict="达成一致")

        zh_text = Path(verdict["transcript_path"]).read_text(encoding="utf-8")
        self.assertIn("Chat Duel 辩论纪要", zh_text)
        self.assertIn("达成共识 (`consensus`)", zh_text)
        self.assertIn("Gemini 4 Neon", zh_text)
        self.assertIn("已认同的观点", zh_text)

        # Export the exact same room in French via explicit locale override.
        fr_path = self.store.export_transcript("架构评审", locale="fr")
        fr_text = fr_path.read_text(encoding="utf-8")
        self.assertIn("Compte rendu Chat Duel", fr_text)
        self.assertIn("Consensus (`consensus`)", fr_text)
        self.assertIn("Points acceptés", fr_text)

    def test_overview_snapshot_empty_active_and_truncation_guard(self) -> None:
        empty = self.store.get_overview_snapshot(host_locale="zh-CN")
        self.assertIsNone(empty["room"])
        self.assertEqual(empty["resolved_locale"], "zh")
        self.assertIn("Chat Duel", empty["ui_strings"]["app_title"])

        self.store.join_room("big-room", participant_id="a", model_label="Neon", locale="en")
        self.store.join_room("big-room", participant_id="b", model_label="Hydrogen")
        self.store.send_and_wait("big-room", "a", "X" * 3000, stance_tag="opening", wait_seconds=1)
        self.store.wait_for_peer("big-room", "b", wait_seconds=1)
        self.store.send_and_wait("big-room", "b", "Y" * 3000, stance_tag="rebuttal", wait_seconds=1)

        snap = self.store.get_overview_snapshot()
        self.assertEqual(snap["room"]["room_id"], "big-room")
        self.assertFalse(snap["truncated"])
        self.assertEqual(len(snap["messages"]), 2)

        # Force tiny payload cap to verify truncation guard activates cleanly.
        small = self.store.get_overview_snapshot(room_id="big-room", max_payload_bytes=4000)
        self.assertTrue(small["truncated"])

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

    def test_per_sender_hard_round_limit_and_addendum_race_protection(self) -> None:
        self.store.join_room("cap", participant_id="a", max_rounds=1)
        self.store.join_room("cap", participant_id="b")

        res_a = self.store.send_and_wait("cap", "a", "Round 1 A", wait_seconds=1)
        self.assertEqual(res_a["status"], "PEER_THINKING")

        over_a = self.store.send_and_wait("cap", "a", "Illegal extra", wait_seconds=1)
        self.assertEqual(over_a["status"], "ROUND_LIMIT_REACHED")
        self.assertTrue(over_a["rejected_over_limit"])
        self.assertEqual(self.store.get_status("cap")["total_messages"], 1)

        self.store.wait_for_peer("cap", "b", wait_seconds=1)
        res_b = self.store.send_and_wait("cap", "b", "Round 1 B", wait_seconds=2)
        self.assertEqual(res_b["status"], "ROUND_LIMIT_REACHED")

        with self.assertRaises(ValueError):
            self.store.conclude_room("cap", "outsider", outcome="deadlock", verdict="Should fail")

        c1 = self.store.conclude_room("cap", "b", outcome="deadlock", verdict="B verdict")
        c2 = self.store.conclude_room("cap", "a", outcome="consensus", verdict="A closing note")
        self.assertTrue(c2["already_concluded"])
        self.assertTrue(c2["addendum_recorded"])
        self.assertEqual(c1["transcript_path"], c2["transcript_path"])
        md_text = Path(c1["transcript_path"]).read_text(encoding="utf-8")
        self.assertIn("B verdict", md_text)
        self.assertIn("A closing note", md_text)

    def test_reset_auto_archives_and_unicode_reserved_names(self) -> None:
        self.store.join_room("reusable", participant_id="a", topic="Old topic")
        self.store.send_and_wait("reusable", "a", "Important draft message", wait_seconds=1)
        fresh = self.store.join_room("reusable", participant_id="a", reset=True, topic="New topic")
        self.assertTrue(Path(fresh["archived_previous_transcript"]).exists())

        self.assertEqual(normalize_room_id("架构评审"), "架构评审")
        self.assertNotEqual(normalize_room_id("v2方案甲"), normalize_room_id("v2方案乙"))
        for bad in ("..", "../secret", "a..b", "   ", "---"):
            with self.assertRaises(ValueError):
                normalize_room_id(bad)

        self.store.join_room("CON", participant_id="a")
        c = self.store.conclude_room("CON", "a", outcome="consensus", verdict="Safe")
        self.assertIn("room-CON", Path(c["transcript_path"]).name)

    def test_legacy_v01_and_v11_schema_migrations(self) -> None:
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
            CREATE TABLE participants (
                room_id TEXT NOT NULL,
                participant_id TEXT NOT NULL,
                client_label TEXT NOT NULL DEFAULT '',
                stance TEXT NOT NULL DEFAULT '',
                joined_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                last_read_seq INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (room_id, participant_id)
            );
            INSERT INTO rooms (room_id, topic, status, max_rounds, created_at, updated_at)
            VALUES ('legacy-1', 'Old room', 'open', 4, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            INSERT INTO participants (room_id, participant_id, joined_at, last_seen_at)
            VALUES ('legacy-1', 'p1', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            """
        )
        conn.commit()
        conn.close()

        migrated = DuelStore(db_path=old_db, transcripts_dir=self.root / "legacy_tr")
        status = migrated.get_status("legacy-1")
        self.assertEqual(status["locale"], "")
        self.assertEqual(status["revision"], 0)
        self.assertEqual(status["participants"][0]["model_label"], "")

    def test_v13_room_not_found_revision_readonly_and_on_demand_markdown(self) -> None:
        missing_db = self.root / "never_created" / "duels.db"
        ro_missing = DuelStore(db_path=missing_db, readonly=True)
        self.assertFalse(missing_db.exists())
        self.assertFalse(missing_db.parent.exists())

        with self.assertRaises(RoomNotFoundError):
            self.store.get_status("no-such-room")
        with self.assertRaises(RoomNotFoundError):
            self.store.export_transcript("no-such-room")

        self.store.join_room("rev-1", participant_id="a", locale="zh", topic="版本测试")
        self.store.join_room("rev-1", participant_id="b")
        s1 = self.store.get_status("rev-1")
        self.assertGreaterEqual(s1["revision"], 1)

        self.store.send_and_wait("rev-1", "a", "中文长文本" * 500, stance_tag="opening", wait_seconds=1)
        s2 = self.store.get_status("rev-1")
        self.assertGreater(s2["revision"], s1["revision"])

        ro = DuelStore(db_path=self.root / "duels.db", readonly=True)
        compact = ro.get_overview_snapshot(room_id="rev-1", include_markdown=False)
        self.assertEqual(compact["markdown"], "")
        self.assertEqual(compact["room"]["revision"], s2["revision"])
        full = ro.get_overview_snapshot(room_id="rev-1", include_markdown=True)
        self.assertIn("Chat Duel 辩论纪要", full["markdown"])

        # Multibyte UTF-8 truncation must succeed without broken encoding.
        tiny = ro.get_overview_snapshot(room_id="rev-1", include_markdown=True, max_payload_bytes=2000)
        self.assertTrue(tiny["truncated"])
        tiny["markdown"].encode("utf-8")

        # Readonly store must reject write operations.
        with self.assertRaises(ValueError):
            ro.export_transcript("rev-1")

    def test_v13_concurrent_conclude_and_export_preserve_addendum(self) -> None:
        self.store.join_room("xproc", participant_id="a", locale="en")
        self.store.join_room("xproc", participant_id="b")
        self.store.send_and_wait("xproc", "a", "Proposal A", wait_seconds=1)
        self.store.wait_for_peer("xproc", "b", wait_seconds=1)
        self.store.send_and_wait("xproc", "b", "Proposal B", wait_seconds=1)

        # Spawn concurrent conclude + export calls using independent DuelStore instances.
        errors: list[Exception] = []
        results: list[dict] = []
        res_lock = threading.Lock()

        def worker(pid: str, verdict: str) -> None:
            try:
                local_store = DuelStore(db_path=self.root / "duels.db", transcripts_dir=self.root / "transcripts")
                res = local_store.conclude_room("xproc", pid, outcome="deadlock", verdict=verdict)
                with res_lock:
                    results.append(res)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        def exporter() -> None:
            try:
                local_store = DuelStore(db_path=self.root / "duels.db", transcripts_dir=self.root / "transcripts")
                local_store.export_transcript("xproc")
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=("a", "Verdict Alpha")),
            threading.Thread(target=worker, args=("b", "Verdict Beta")),
            threading.Thread(target=exporter),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        paths = {r["transcript_path"] for r in results}
        self.assertEqual(len(paths), 1)
        final_md = Path(next(iter(paths))).read_text(encoding="utf-8")
        self.assertIn("Verdict Alpha", final_md)
        self.assertIn("Verdict Beta", final_md)
        self.assertTrue((self.root / "transcripts" / ".transcript.lock").exists())

    def test_v14_objection_ledger_and_concession_rationale(self) -> None:
        self.store.join_room("ledger-1", participant_id="a", locale="en")
        self.store.join_room("ledger-1", participant_id="b")

        r1 = self.store.send_and_wait(
            "ledger-1",
            "a",
            "Use WAL",
            stance_tag="opening",
            objections=["HTTP daemon leaks orphan ports", "No auth layer"],
            wait_seconds=1,
        )
        self.assertEqual(r1["sent"]["objection_ids"], ["O1", "O2"])

        self.store.wait_for_peer("ledger-1", "b", wait_seconds=1)
        # Concession without changed_mind_because must fail.
        with self.assertRaises(ValueError):
            self.store.send_and_wait("ledger-1", "b", "I agree", stance_tag="concession", wait_seconds=1)

        r2 = self.store.send_and_wait(
            "ledger-1",
            "b",
            "Fair point on ports; let's bind loopback or drop daemon.",
            stance_tag="concession",
            agreements=["Zero daemon avoids orphan ports"],
            addressed_objections=[
                {"id": "O1", "status": "conceded", "note": "Verified on Windows"},
                {"id": "O2", "status": "addressed", "note": "Loopback-only"},
            ],
            changed_mind_because="Reproduced port conflict on restart.",
            objections=["Need cross-process lock"],
            wait_seconds=1,
        )
        self.assertEqual(r2["sent"]["objection_ids"], ["O3"])

        snap = self.store.get_overview_snapshot(room_id="ledger-1")
        ledger = snap["ledger"]
        self.assertEqual([x["id"] for x in ledger["unresolved"]], ["O3"])
        self.assertEqual({x["id"] for x in ledger["resolved"]}, {"O1", "O2"})
        self.assertEqual(len(ledger["agreements"]), 1)
        self.assertIn("O3", snap["markdown"])
        self.assertIn("Reproduced port conflict on restart.", snap["markdown"])

    def test_v14_blind_opening_seals_until_both_submit_and_unlocks_simultaneously(self) -> None:
        self.store.join_room("blind-1", participant_id="a", locale="en", blind_opening=True)
        # A submits sealed Round 1 first.
        ra = self.store.send_and_wait("blind-1", "a", "Secret proposal A", stance_tag="opening", objections=["Risk A"], wait_seconds=1)
        self.assertEqual(ra["status"], "PEER_THINKING")
        self.assertEqual(ra["peer_state"], "blind_waiting")

        # B joins late; cursor must stay at 0 and peer content must be hidden!
        jb = self.store.join_room("blind-1", participant_id="b")
        self.assertTrue(jb["blind_locked"])
        self.assertEqual(jb["existing_messages"], [])
        self.assertEqual(jb["sealed_peer_count"], 1)
        b_row = [p for p in jb["participants"] if p["participant_id"] == "b"][0]
        self.assertEqual(b_row["last_read_seq"], 0)

        # Redacted status & overview snapshot must hide secret content and objection text.
        redacted = self.store.get_status("blind-1", redact_sealed=True)
        self.assertTrue(redacted["messages"][0]["sealed"])
        self.assertEqual(redacted["messages"][0]["content"], "")
        ov = self.store.get_overview_snapshot(room_id="blind-1", include_markdown=True)
        self.assertTrue(ov["room"]["blind_locked"])
        self.assertTrue(ov["messages"][0]["sealed"])
        self.assertNotIn("Secret proposal A", ov["markdown"])
        self.assertEqual(ov["ledger"]["unresolved"], [])

        # B calling wait_for_peer does NOT leak A's message and guides B to submit Round 1.
        wb = self.store.wait_for_peer("blind-1", "b", wait_seconds=1)
        self.assertEqual(wb["status"], "PEER_THINKING")
        self.assertEqual(wb["peer_state"], "blind_waiting")
        self.assertEqual(wb["new_messages"], [])

        # B submits Round 1 -> unlocks both immediately!
        rb = self.store.send_and_wait("blind-1", "b", "Secret proposal B", stance_tag="opening", wait_seconds=1)
        self.assertEqual(rb["status"], "PEER_REPLIED")
        self.assertTrue(rb["blind_unlocked"])
        self.assertEqual(rb["new_messages"][0]["content"], "Secret proposal A")

        # A now wakes up and receives B's Round 1 with symmetric blind_unlocked signal.
        wa = self.store.wait_for_peer("blind-1", "a", wait_seconds=1)
        self.assertEqual(wa["status"], "PEER_REPLIED")
        self.assertTrue(wa["blind_unlocked"])
        self.assertIn("Blind opening unlocked!", wa["next_action"])
        self.assertEqual(wa["new_messages"][0]["content"], "Secret proposal B")

        ov2 = self.store.get_overview_snapshot(room_id="blind-1", include_markdown=True)
        self.assertFalse(ov2["room"]["blind_locked"])
        self.assertIn("Secret proposal A", ov2["markdown"])
        self.assertIn("Secret proposal B", ov2["markdown"])

    def test_v14_delete_and_prune_rooms_protect_active_and_external_files(self) -> None:
        self.store.join_room("keep-live", participant_id="a")
        self.store.join_room("old-done", participant_id="a")
        c = self.store.conclude_room("old-done", "a", outcome="consensus", verdict="Done")
        tr_file = Path(c["transcript_path"])
        self.assertTrue(tr_file.exists())

        # Backdate old-done so prune catches it.
        conn = self.store._connect()
        try:
            conn.execute("UPDATE rooms SET updated_at = '2020-01-01T00:00:00Z' WHERE room_id = 'old-done'")
        finally:
            conn.close()

        pruned = self.store.prune_rooms(older_than_days=30, delete_transcripts=False, vacuum=True)
        self.assertEqual(pruned["deleted_rooms"], ["old-done"])
        self.assertTrue(tr_file.exists())
        self.assertTrue(pruned["vacuumed"])
        self.assertEqual([r["room_id"] for r in self.store.list_rooms()], ["keep-live"])

        # Delete single room with delete_transcript=True removes owned file safely.
        self.store.join_room("rm-me", participant_id="a")
        c2 = self.store.conclude_room("rm-me", "a", outcome="deadlock", verdict="Bye")
        tr2 = Path(c2["transcript_path"])
        self.assertTrue(tr2.exists())
        res = self.store.delete_room("rm-me", delete_transcript=True)
        self.assertTrue(res["deleted"])
        self.assertTrue(res["transcript_deleted"])
        self.assertFalse(tr2.exists())

    def test_v141_conceded_requires_reason_and_ledger_payload_budget(self) -> None:
        self.store.join_room("conc-1", participant_id="a", locale="en")
        self.store.join_room("conc-1", participant_id="b")
        self.store.send_and_wait("conc-1", "a", "Proposal A", stance_tag="opening", wait_seconds=1)
        self.store.wait_for_peer("conc-1", "b", wait_seconds=1)

        with self.assertRaises(ValueError):
            self.store.conclude_room("conc-1", "b", outcome="conceded", verdict="You win")

        done = self.store.conclude_room(
            "conc-1",
            "b",
            outcome="conceded",
            verdict="Adopt A",
            changed_mind_because="Benchmarks showed 3x lower lock contention.",
        )
        self.assertEqual(done["changed_mind_because"], "Benchmarks showed 3x lower lock contention.")
        md = Path(done["transcript_path"]).read_text(encoding="utf-8")
        self.assertIn("Benchmarks showed 3x lower lock contention.", md)

        # Addendum with outcome='conceded' must also require changed_mind_because.
        with self.assertRaises(ValueError):
            self.store.conclude_room("conc-1", "a", outcome="conceded", verdict="Me too")

        # Ledger trimming keeps overview snapshot within payload budget.
        self.store.join_room("big-ledger", participant_id="a", locale="en", max_rounds=10)
        self.store.join_room("big-ledger", participant_id="b")
        huge_objs = [f"Obj {i}: " + ("Z" * 500) for i in range(15)]
        self.store.send_and_wait("big-ledger", "a", "Body", objections=huge_objs, agreements=huge_objs[:6], wait_seconds=1)
        snap = self.store.get_overview_snapshot(room_id="big-ledger", include_markdown=False, max_payload_bytes=8000)
        self.assertTrue(snap["truncated"])
        self.assertTrue(snap["ledger"].get("truncated"))
        import json
        self.assertLessEqual(len(json.dumps(snap, ensure_ascii=False).encode("utf-8")), 8000)


if __name__ == "__main__":
    unittest.main()
