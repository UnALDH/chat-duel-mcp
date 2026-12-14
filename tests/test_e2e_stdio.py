"""End-to-end stdio MCP tests (V1.1):
- Two real independent stdio processes dueling across rounds
- MCP annotations, protocol version negotiation (2025-11-25), and JSON-RPC -32602 checks
- Strict parameter validation (e.g. reset="false" never wipes rooms)
- Non-blocking ping while wait_for_peer is active, notifications/cancelled suppression, and clean EOF shutdown
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_PY = REPO_ROOT / "server.py"


class StdioMCPClient:
    def __init__(self, db_path: Path, transcripts_dir: Path) -> None:
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["CHAT_DUEL_DB"] = str(db_path)
        env["CHAT_DUEL_TRANSCRIPTS_DIR"] = str(transcripts_dir)
        self.proc = subprocess.Popen(
            [sys.executable, str(SERVER_PY)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self._next_id = 1

    def send_rpc_nowait(self, method: str, params: dict | None = None) -> int:
        req_id = self._next_id
        self._next_id += 1
        payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        return req_id

    def read_response(self) -> dict:
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"Server closed stdout unexpectedly. stderr={err}")
        return json.loads(line)

    def rpc(self, method: str, params: dict | None = None) -> dict:
        self.send_rpc_nowait(method, params)
        return self.read_response()

    def notify(self, method: str, params: dict | None = None) -> None:
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def call_tool(self, name: str, arguments: dict) -> dict:
        resp = self.rpc("tools/call", {"name": name, "arguments": arguments})
        if "error" in resp:
            raise AssertionError(f"Unexpected JSON-RPC error for {name}: {resp['error']}")
        result = resp["result"]
        if result.get("isError"):
            raise AssertionError(f"Tool {name} returned error: {result}")
        return json.loads(result["content"][0]["text"])

    def call_tool_raw(self, name: str, arguments: object) -> dict:
        return self.rpc("tools/call", {"name": name, "arguments": arguments})

    def close(self) -> float:
        t0 = time.monotonic()
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
            self.proc.wait(timeout=5)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=5)
            for stream in (self.proc.stdout, self.proc.stderr):
                if stream and not stream.closed:
                    stream.close()
        return time.monotonic() - t0


class TwoProcessE2EDuelTests(unittest.TestCase):
    def test_protocol_version_annotations_strict_params_and_errors(self) -> None:
        """P0-4 & P1-1: Verify 2025-11-25 fallback, tool annotations, -32602, and strict param parsing."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = StdioMCPClient(root / "duels.db", root / "transcripts")
            try:
                # Unknown future protocol version should fall back to latest supported (2025-11-25)
                init = client.rpc("initialize", {"protocolVersion": "2026-09-01", "clientInfo": {"name": "test"}})
                self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
                self.assertEqual(init["result"]["serverInfo"]["version"], "1.1.0")
                client.notify("notifications/initialized")

                # Verify annotations on tools/list
                tools = {t["name"]: t for t in client.rpc("tools/list")["result"]["tools"]}
                self.assertTrue(tools["wait_for_peer"]["annotations"]["readOnlyHint"])
                self.assertFalse(tools["wait_for_peer"]["annotations"]["idempotentHint"])
                self.assertTrue(tools["get_duel_status"]["annotations"]["readOnlyHint"])
                self.assertFalse(tools["join_duel"]["annotations"]["destructiveHint"])

                # Unknown tool name and non-object arguments must return JSON-RPC -32602
                err_unknown = client.call_tool_raw("nonexistent_tool", {})
                self.assertEqual(err_unknown["error"]["code"], -32602)
                err_bad_args = client.call_tool_raw("list_duels", ["not", "an", "object"])
                self.assertEqual(err_bad_args["error"]["code"], -32602)

                # Strict parameter parsing: reset="false" must NOT reset an active room!
                client.call_tool("join_duel", {"room_id": "strict-1", "participant_id": "a"})
                client.call_tool("send_and_wait", {"room_id": "strict-1", "participant_id": "a", "message": "Keep me", "wait_seconds": 1})
                j2 = client.call_tool("join_duel", {"room_id": "strict-1", "participant_id": "b", "reset": "false"})
                self.assertFalse(j2["created_new_room"])
                self.assertEqual(len(j2["existing_messages"]), 1)

                # Invalid types / None required strings return crisp tool isError messages
                bad_null = client.call_tool_raw("join_duel", {"room_id": None})
                self.assertTrue(bad_null["result"]["isError"])
                self.assertIn("room_id", bad_null["result"]["content"][0]["text"])

                bad_int = client.call_tool_raw("wait_for_peer", {"room_id": "strict-1", "participant_id": 123})
                self.assertTrue(bad_int["result"]["isError"])
                self.assertIn("participant_id", bad_int["result"]["content"][0]["text"])
            finally:
                client.close()

    def test_concurrent_ping_cancellation_and_fast_eof_shutdown(self) -> None:
        """P0-6: ping responds immediately during wait_for_peer; cancel suppresses reply; EOF exits fast."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = StdioMCPClient(root / "duels.db", root / "transcripts")
            try:
                client.rpc("initialize", {"protocolVersion": "2025-11-25"})
                client.notify("notifications/initialized")
                client.call_tool("join_duel", {"room_id": "cancel-room", "participant_id": "solo"})

                # Start a long 15s wait_for_peer without blocking the test thread
                wait_id = client.send_rpc_nowait(
                    "tools/call",
                    {"name": "wait_for_peer", "arguments": {"room_id": "cancel-room", "participant_id": "solo", "wait_seconds": 15}},
                )
                time.sleep(0.15)

                # Send ping while wait_for_peer is actively blocking -> MUST reply in < 0.8s!
                t0 = time.monotonic()
                ping_id = client.send_rpc_nowait("ping")
                ping_resp = client.read_response()
                ping_elapsed = time.monotonic() - t0
                self.assertEqual(ping_resp["id"], ping_id)
                self.assertEqual(ping_resp["result"], {})
                self.assertLess(ping_elapsed, 0.8)

                # Cancel the blocked wait_for_peer per MCP spec -> no response for wait_id
                client.notify("notifications/cancelled", {"requestId": wait_id, "reason": "user stopped"})
                time.sleep(0.35)

                # Next ping must arrive directly without a stray response for wait_id
                ping2_id = client.send_rpc_nowait("ping")
                ping2_resp = client.read_response()
                self.assertEqual(ping2_resp["id"], ping2_id)

                # Start another 15s wait_for_peer and immediately close stdin -> must exit in < 1.5s!
                client.send_rpc_nowait(
                    "tools/call",
                    {"name": "wait_for_peer", "arguments": {"room_id": "cancel-room", "participant_id": "solo", "wait_seconds": 15}},
                )
                time.sleep(0.15)
                exit_elapsed = client.close()
                self.assertLess(exit_elapsed, 1.5)
            finally:
                if client.proc.poll() is None:
                    client.close()

    def test_two_real_stdio_mcp_servers_duel_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "shared_duels.db"
            tr_dir = root / "transcripts"

            win_a = StdioMCPClient(db_path, tr_dir)
            win_b = StdioMCPClient(db_path, tr_dir)
            try:
                for client in (win_a, win_b):
                    init = client.rpc("initialize", {"protocolVersion": "2025-11-25", "clientInfo": {"name": "test"}})
                    self.assertEqual(init["result"]["serverInfo"]["name"], "chat-duel-mcp")
                    client.notify("notifications/initialized")

                ja = win_a.call_tool(
                    "join_duel",
                    {
                        "room_id": "架构对决",
                        "participant_id": "antigravity",
                        "client_label": "antigravity",
                        "topic": "同步 HTTP 轮询 vs 本地 SQLite 接力",
                        "stance": "主张用本地 SQLite WAL 短阻塞接力",
                        "max_rounds": 4,
                    },
                )
                jb = win_b.call_tool(
                    "join_duel",
                    {
                        "room_id": "架构对决",
                        "participant_id": "antigravity",
                        "client_label": "antigravity",
                        "stance": "主张起一个常驻 HTTP 守护进程",
                    },
                )
                aid = ja["assigned_participant_id"]
                bid = jb["assigned_participant_id"]
                self.assertEqual(aid, "antigravity")
                self.assertEqual(bid, "antigravity-2")

                b_trace: list[dict] = []

                def session_b_flow() -> None:
                    m1 = win_b.call_tool("wait_for_peer", {"room_id": "架构对决", "participant_id": bid, "wait_seconds": 10})
                    b_trace.append(m1)
                    m2 = win_b.call_tool(
                        "send_and_wait",
                        {
                            "room_id": "架构对决",
                            "participant_id": bid,
                            "message": "HTTP 守护进程能做 SSE 推送，响应更快。",
                            "stance_tag": "rebuttal",
                            "objections": ["轮询 SQLite 会有延迟"],
                            "wait_seconds": 10,
                        },
                    )
                    b_trace.append(m2)
                    end = win_b.call_tool(
                        "conclude_duel",
                        {
                            "room_id": "架构对决",
                            "participant_id": bid,
                            "outcome": "conceded",
                            "verdict": "被说服：0.25s 只读轮询对大模型思考耗时完全无感，且零端口冲突。",
                        },
                    )
                    b_trace.append(end)

                tb = threading.Thread(target=session_b_flow)
                tb.start()

                a1 = win_a.call_tool(
                    "send_and_wait",
                    {
                        "room_id": "架构对决",
                        "participant_id": aid,
                        "message": "本地 SQLite WAL 不占端口、不用常驻守护进程，跨客户端最稳。",
                        "stance_tag": "opening",
                        "wait_seconds": 10,
                    },
                )
                self.assertEqual(a1["status"], "PEER_REPLIED")
                self.assertIn("SSE", a1["new_messages"][0]["content"])

                a2 = win_a.call_tool(
                    "send_and_wait",
                    {
                        "room_id": "架构对决",
                        "participant_id": aid,
                        "message": "模型单次思考要 5~30 秒，0.25 秒只读 SQLite 轮询体感为零，且零端口冲突。",
                        "stance_tag": "rebuttal",
                        "agreements": ["高并发 Web 场景 SSE 确实快"],
                        "objections": ["本地 MCP 会话场景下常驻 HTTP 端口管理反而是故障点"],
                        "wait_seconds": 10,
                    },
                )
                tb.join(timeout=10)
                self.assertFalse(tb.is_alive())

                self.assertEqual(a2["status"], "CONCLUDED")
                self.assertEqual(a2["outcome"], "conceded")
                self.assertEqual(b_trace[-1]["status"], "CONCLUDED")

                transcript = Path(a2["transcript_path"])
                self.assertTrue(transcript.exists())
                content = transcript.read_text(encoding="utf-8")
                self.assertIn("零端口冲突", content)
                self.assertIn("被说服", content)
            finally:
                win_a.close()
                win_b.close()


if __name__ == "__main__":
    unittest.main()
