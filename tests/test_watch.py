"""Security and functionality tests for the local loopback-only watch HTTP viewer (V1.2)."""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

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
        self.assertIn("content-security-policy", headers)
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
        self.assertEqual(len(snap["messages"]), 1)
        self.assertEqual(snap["participants"][0]["model_label"], "Neon")

        # Manual locale override via query string
        status3, _, body3 = self._get("/api/overview?room_id=live-1&locale=fr")
        self.assertEqual(status3, 200)
        snap_fr = json.loads(body3.decode("utf-8"))
        self.assertEqual(snap_fr["resolved_locale"], "fr")
        self.assertEqual(snap_fr["ui_strings"]["debate_log"], "Journal du débat")


if __name__ == "__main__":
    unittest.main()
