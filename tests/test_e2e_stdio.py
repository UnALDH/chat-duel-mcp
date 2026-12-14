"""End-to-end test: spawn TWO real stdio MCP server processes and run a full live debate."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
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

    def rpc(self, method: str, params: dict | None = None) -> dict:
        req_id = self._next_id
        self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"Server closed stdout unexpectedly. stderr={err}")
        return json.loads(line)

    def notify(self, method: str, params: dict | None = None) -> None:
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def call_tool(self, name: str, arguments: dict) -> dict:
        resp = self.rpc("tools/call", {"name": name, "arguments": arguments})
        result = resp["result"]
        if result.get("isError"):
            raise AssertionError(f"Tool {name} returned error: {result}")
        return json.loads(result["content"][0]["text"])

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=5)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=5)
            for stream in (self.proc.stdout, self.proc.stderr):
                if stream:
                    stream.close()


class TwoProcessE2EDuelTests(unittest.TestCase):
    def test_two_real_stdio_mcp_servers_duel_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "shared_duels.db"
            tr_dir = root / "transcripts"

            win_a = StdioMCPClient(db_path, tr_dir)
            win_b = StdioMCPClient(db_path, tr_dir)
            try:
                # 1. MCP Handshake on both independent processes
                for client in (win_a, win_b):
                    init = client.rpc("initialize", {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test"}})
                    self.assertEqual(init["result"]["serverInfo"]["name"], "chat-duel-mcp")
                    client.notify("notifications/initialized")
                    tools = client.rpc("tools/list")["result"]["tools"]
                    tool_names = {t["name"] for t in tools}
                    self.assertIn("join_duel", tool_names)
                    self.assertIn("send_and_wait", tool_names)
                    self.assertIn("conclude_duel", tool_names)

                # 2. Both join the same room (even with identical preferred name!)
                ja = win_a.call_tool(
                    "join_duel",
                    {
                        "room_id": "arch-duel",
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
                        "room_id": "arch-duel",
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
                    # Wait for A's opening
                    m1 = win_b.call_tool("wait_for_peer", {"room_id": "arch-duel", "participant_id": bid, "wait_seconds": 10})
                    b_trace.append(m1)
                    # Round 1 rebuttal
                    m2 = win_b.call_tool(
                        "send_and_wait",
                        {
                            "room_id": "arch-duel",
                            "participant_id": bid,
                            "message": "HTTP 守护进程能做 SSE 推送，响应更快。",
                            "stance_tag": "rebuttal",
                            "objections": ["轮询 SQLite 会有延迟"],
                            "wait_seconds": 10,
                        },
                    )
                    b_trace.append(m2)
                    # Persuaded in Round 2 -> conclude!
                    end = win_b.call_tool(
                        "conclude_duel",
                        {
                            "room_id": "arch-duel",
                            "participant_id": bid,
                            "outcome": "conceded",
                            "verdict": "被说服：0.25s 轮询对大模型思考耗时完全无感，而 SQLite WAL 省掉了端口冲突和守护进程保活问题。",
                        },
                    )
                    b_trace.append(end)

                tb = threading.Thread(target=session_b_flow)
                tb.start()

                # Session A Round 1 opening
                a1 = win_a.call_tool(
                    "send_and_wait",
                    {
                        "room_id": "arch-duel",
                        "participant_id": aid,
                        "message": "本地 SQLite WAL 不占端口、不用常驻守护进程，跨客户端最稳。",
                        "stance_tag": "opening",
                        "wait_seconds": 10,
                    },
                )
                self.assertEqual(a1["status"], "PEER_REPLIED")
                self.assertIn("SSE", a1["new_messages"][0]["content"])

                # Session A Round 2 rebuttal -> wakes up when B concludes
                a2 = win_a.call_tool(
                    "send_and_wait",
                    {
                        "room_id": "arch-duel",
                        "participant_id": aid,
                        "message": "模型单次思考要 5~30 秒，0.25 秒 SQLite 轮询体感为零，且零端口冲突。",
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
