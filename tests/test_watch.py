"""Security and functionality tests for the local loopback-only watch HTTP viewer (V1.2)."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from chat_duel_mcp.store import DuelStore
from chat_duel_mcp.watch import create_watch_server


class WatchServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "duels.db"
        self.server, self.port = create_watch_server(db_path=self.db_path, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.tmp.cleanup()

    def _get(self, path: str, host: str | None = None) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            headers = {"Host": host or f"127.0.0.1:{self.port}"}
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, body
        finally:
            conn.close()

    def test_html_index_headers_and_no_wildcard_cors(self) -> None:
        status, headers, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        csp = headers["content-security-policy"]
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("base-uri 'none'", csp)
        self.assertIn("form-action 'none'", csp)
        self.assertIn("object-src 'none'", csp)
        self.assertEqual(headers["x-frame-options"], "DENY")
        self.assertEqual(headers["referrer-policy"], "no-referrer")
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertIn(b"<!doctype html>", body.lower())

    def test_rejects_spoofed_host_header_against_dns_rebinding(self) -> None:
        status, _, _ = self._get("/api/overview", host="evil.attacker.example")
        self.assertEqual(status, 403)

    def test_api_overview_handles_missing_db_then_streams_live_localized_duel(self) -> None:
        # Before DB exists, /api/overview returns empty room cleanly WITHOUT creating an empty DB file.
        status, headers, body = self._get("/api/overview?host_locale=zh-CN")
        self.assertEqual(status, 200)
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertFalse(self.db_path.exists())
        data = json.loads(body.decode("utf-8"))
        self.assertIsNone(data["room"])
        self.assertEqual(data["resolved_locale"], "zh")

        # Create a live duel and query again
        store = DuelStore(db_path=self.db_path, transcripts_dir=self.root / "tr")
        store.join_room("live-1", participant_id="a", model_label="Neon", locale="zh", topic="面板测试")
        store.join_room("live-1", participant_id="b", model_label="Hydrogen")
        store.send_and_wait("live-1", "a", "第一条发言", stance_tag="opening", wait_seconds=1)

        status2, _, body2 = self._get("/api/overview?room_id=live-1")
        self.assertEqual(status2, 200)
        snap = json.loads(body2.decode("utf-8"))
        self.assertEqual(snap["room"]["room_id"], "live-1")
        self.assertEqual(snap["resolved_locale"], "zh")
        self.assertEqual(snap["markdown"], "")
        self.assertEqual(len(snap["messages"]), 1)
        self.assertEqual(snap["participants"][0]["model_label"], "Neon")

        # On-demand markdown via include_markdown=1 and /api/transcript endpoint
        status_md, _, body_md = self._get("/api/overview?room_id=live-1&include_markdown=1")
        self.assertEqual(status_md, 200)
        snap_md = json.loads(body_md.decode("utf-8"))
        self.assertIn("Chat Duel 辩论纪要", snap_md["markdown"])

        status_tr, tr_headers, tr_body = self._get("/api/transcript?room_id=live-1&locale=zh&download=1")
        self.assertEqual(status_tr, 200)
        self.assertIn("text/markdown", tr_headers["content-type"])
        self.assertIn("attachment;", tr_headers["content-disposition"])
        self.assertIn("Chat Duel 辩论纪要", tr_body.decode("utf-8"))

        # Manual locale override via query string
        status3, _, body3 = self._get("/api/overview?room_id=live-1&locale=fr")
        self.assertEqual(status3, 200)
        snap_fr = json.loads(body3.decode("utf-8"))
        self.assertEqual(snap_fr["resolved_locale"], "fr")
        self.assertEqual(snap_fr["ui_strings"]["debate_log"], "Journal du débat")

    def test_v13_error_status_codes_and_store_instance_reuse(self) -> None:
        # Invalid room_id -> 400 even before DB exists; valid room_id before DB creation stays 200 empty.
        st_bad, _, _ = self._get("/api/overview?room_id=..")
        self.assertEqual(st_bad, 400)
        st_wait_db, _, body_wait = self._get("/api/overview?room_id=future-room")
        self.assertEqual(st_wait_db, 200)
        self.assertIsNone(json.loads(body_wait.decode("utf-8"))["room"])
        st_tr_bad, _, _ = self._get("/api/transcript")
        self.assertEqual(st_tr_bad, 400)

        # Create DB: missing valid room_id -> 404, existing room reuses single readonly DuelStore.
        store = DuelStore(db_path=self.db_path, transcripts_dir=self.root / "tr")
        store.join_room("reuse-1", participant_id="a", locale="en")

        real_cls = DuelStore
        init_calls: list[bool] = []

        def tracking_ctor(*args, **kwargs):
            init_calls.append(bool(kwargs.get("readonly", False)))
            return real_cls(*args, **kwargs)

        with mock.patch("chat_duel_mcp.watch.DuelStore", side_effect=tracking_ctor):
            st_missing, _, _ = self._get("/api/overview?room_id=does-not-exist")
            self.assertEqual(st_missing, 404)
            for _ in range(3):
                st, _, _ = self._get("/api/overview?room_id=reuse-1")
                self.assertEqual(st, 200)

        self.assertEqual(init_calls, [True])


if __name__ == "__main__":
    unittest.main()
