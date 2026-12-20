"""End-to-end stdio MCP tests (V1.2):
- Two real independent stdio processes dueling across rounds
- MCP App resources/list, resources/read, duel_overview compact text vs structuredContent
- Dual-pool concurrency: duel_overview responds immediately even while 4 wait_for_peer calls are blocked
- Non-blocking ping, notifications/cancelled suppression, late cancel no-leak, and fast EOF shutdown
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
    def test_mcp_app_resources_duel_overview_and_strict_params(self) -> None:
        """V1.2: Verify capabilities.resources, resources/read, duel_overview meta & compact text."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = StdioMCPClient(root / "duels.db", root / "transcripts")
            try:
                init = client.rpc("initialize", {"protocolVersion": "2026-09-01", "clientInfo": {"name": "test"}})
                self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
                self.assertEqual(init["result"]["serverInfo"]["version"], "1.4.1")
                self.assertIn("UNTRUSTED debate data", init["result"]["instructions"])
                self.assertIn("resources", init["result"]["capabilities"])
                client.notify("notifications/initialized")

                # MCP App resources/list & resources/read
                res_list = client.rpc("resources/list")["result"]["resources"]
                self.assertEqual(len(res_list), 1)
                self.assertEqual(res_list[0]["uri"], "ui://chat-duel/overview.html")
                self.assertEqual(res_list[0]["mimeType"], "text/html;profile=mcp-app")

                res_read = client.rpc("resources/read", {"uri": "ui://chat-duel/overview.html"})["result"]["contents"]
                self.assertEqual(res_read[0]["mimeType"], "text/html;profile=mcp-app")
                self.assertIn("<!doctype html>", res_read[0]["text"].lower())

                bad_uri = client.rpc("resources/read", {"uri": "ui://unknown/app.html"})
                self.assertEqual(bad_uri["error"]["code"], -32602)

                # Verify duel_overview metadata: aux_pane + global, NO hideFloatingComposer
                tools = {t["name"]: t for t in client.rpc("tools/list")["result"]["tools"]}
                ov_meta = tools["duel_overview"]["_meta"]
                self.assertEqual(ov_meta["ui"]["resourceUri"], "ui://chat-duel/overview.html")
                entrypoints = ov_meta["com.google.antigravity/ui"]["entrypoints"]
                self.assertEqual({e["type"] for e in entrypoints}, {"aux_pane", "global"})
                for ep in entrypoints:
                    self.assertNotIn("hideFloatingComposer", ep)

                # Calling duel_overview with empty {} (as Antigravity entrypoint does) succeeds cleanly
                empty_ov = client.call_tool_raw("duel_overview", {})["result"]
                self.assertFalse(empty_ov["isError"])
                self.assertLess(len(empty_ov["content"][0]["text"]), 200)
                self.assertIn("structuredContent", empty_ov)
                self.assertIsNone(empty_ov["structuredContent"]["room"])

                # Unknown tool & non-object args -> -32602
                self.assertEqual(client.call_tool_raw("nonexistent_tool", {})["error"]["code"], -32602)
                self.assertEqual(client.call_tool_raw("list_duels", ["bad"])["error"]["code"], -32602)

                # Strict params: reset="false" must NOT reset active room
                client.call_tool("join_duel", {"room_id": "strict-1", "participant_id": "a", "locale": "zh"})
                client.call_tool("send_and_wait", {"room_id": "strict-1", "participant_id": "a", "message": "Keep me", "wait_seconds": 1})
                j2 = client.call_tool("join_duel", {"room_id": "strict-1", "participant_id": "b", "reset": "false"})
                self.assertEqual(len(j2["existing_messages"]), 1)

                # duel_overview returns compact text (<200B) and full Chinese structuredContent
                ov_live = client.call_tool_raw("duel_overview", {"room_id": "strict-1"})["result"]
                self.assertLess(len(ov_live["content"][0]["text"]), 200)
                sc = ov_live["structuredContent"]
                self.assertEqual(sc["resolved_locale"], "zh")
                self.assertEqual(sc["room"]["room_id"], "strict-1")
                self.assertEqual(sc["markdown"], "")
                self.assertEqual(len(sc["messages"]), 1)

                # On-demand markdown via include_markdown=true
                ov_md = client.call_tool_raw("duel_overview", {"room_id": "strict-1", "include_markdown": True})["result"]
                self.assertIn("Chat Duel 辩论纪要", ov_md["structuredContent"]["markdown"])
            finally:
                client.close()

    def test_dual_pool_fast_overview_not_starved_by_blocking_waits_and_cancellation(self) -> None:
        """V1.2: 4 concurrent wait_for_peer calls must NOT block duel_overview or ping; EOF exits fast."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = StdioMCPClient(root / "duels.db", root / "transcripts")
            try:
                client.rpc("initialize", {"protocolVersion": "2025-11-25"})
                client.notify("notifications/initialized")
                for i in range(4):
                    client.call_tool("join_duel", {"room_id": f"busy-{i}", "participant_id": "solo"})

                # Occupy 4 blocking wait workers simultaneously
                wait_ids = [
                    client.send_rpc_nowait(
                        "tools/call",
                        {"name": "wait_for_peer", "arguments": {"room_id": f"busy-{i}", "participant_id": "solo", "wait_seconds": 15}},
                    )
                    for i in range(4)
                ]
                time.sleep(0.15)

                # 1. ping replies inline in < 0.8s
                t0 = time.monotonic()
                ping_id = client.send_rpc_nowait("ping")
                ping_resp = client.read_response()
                self.assertEqual(ping_resp["id"], ping_id)
                self.assertLess(time.monotonic() - t0, 0.8)

                # 2. duel_overview runs on fast_executor and replies in < 0.8s despite 4 blocked waits!
                t1 = time.monotonic()
                ov_id = client.send_rpc_nowait("tools/call", {"name": "duel_overview", "arguments": {"room_id": "busy-0"}})
                ov_resp = client.read_response()
                self.assertEqual(ov_resp["id"], ov_id)
                self.assertEqual(ov_resp["result"]["structuredContent"]["room"]["room_id"], "busy-0")
                self.assertLess(time.monotonic() - t1, 0.8)

                # 3. Cancel all 4 waits + send a late cancel for already-completed ping_id (no crash/leak)
                for wid in wait_ids:
                    client.notify("notifications/cancelled", {"requestId": wid})
                client.notify("notifications/cancelled", {"requestId": ping_id})
                time.sleep(0.35)

                # Next ping arrives cleanly with zero stray responses from cancelled waits
                # Also verify unhashable/bool requestId values do not crash or falsely cancel int IDs.
                client.notify("notifications/cancelled", {"requestId": []})
                client.notify("notifications/cancelled", {"requestId": True})
                assert client.proc.stdin is not None
                client.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": [], "method": "tools/call", "params": {"name": "list_duels", "arguments": {}}}) + "\n")
                client.proc.stdin.flush()
                bad_id_resp = client.read_response()
                self.assertEqual(bad_id_resp["error"]["code"], -32600)
                ping2_id = client.send_rpc_nowait("ping")
                self.assertEqual(client.read_response()["id"], ping2_id)

                # EOF shutdown with an active 15s wait exits in < 1.5s
                client.send_rpc_nowait(
                    "tools/call",
                    {"name": "wait_for_peer", "arguments": {"room_id": "busy-0", "participant_id": "solo", "wait_seconds": 15}},
                )
                time.sleep(0.15)
                self.assertLess(client.close(), 1.5)
            finally:
                if client.proc.poll() is None:
                    client.close()

    def test_two_real_stdio_mcp_servers_cross_model_duel_end_to_end(self) -> None:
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
                        "model_label": "Gemini 4 Neon",
                        "locale": "zh",
                        "topic": "原生 MCP App 侧边面板 vs 外部网页",
                        "stance": "主张预构建单文件 HTML 兼顾双承载面",
                        "max_rounds": 4,
                    },
                )
                jb = win_b.call_tool(
                    "join_duel",
                    {
                        "room_id": "架构对决",
                        "participant_id": "antigravity",
                        "client_label": "antigravity",
                        "model_label": "Hydrogen",
                        "stance": "主张纯 CLI 输出",
                    },
                )
                aid = ja["assigned_participant_id"]
                bid = jb["assigned_participant_id"]

                b_trace: list[dict] = []

                def session_b_flow() -> None:
                    m1 = win_b.call_tool("wait_for_peer", {"room_id": "架构对决", "participant_id": bid, "wait_seconds": 10})
                    b_trace.append(m1)
                    m2 = win_b.call_tool(
                        "send_and_wait",
                        {
                            "room_id": "架构对决",
                            "participant_id": bid,
                            "message": "纯 CLI 最简单。",
                            "stance_tag": "rebuttal",
                            "objections": ["不想引入运行时前端依赖"],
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
                            "verdict": "被说服：预构建静态单文件既保住零 Python 依赖又实现原生侧边直播。",
                            "changed_mind_because": "实测双进程下无需端口和常驻 daemon，Antigravity 原生侧栏直出且其他 IDE 可复用 watch。",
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
                        "message": "预构建单文件 HTML 零 Python 运行时依赖，Antigravity 原生侧栏直出。",
                        "stance_tag": "opening",
                        "wait_seconds": 10,
                    },
                )
                self.assertEqual(a1["status"], "PEER_REPLIED")

                a2 = win_a.call_tool(
                    "send_and_wait",
                    {
                        "room_id": "架构对决",
                        "participant_id": aid,
                        "message": "且其他 IDE 还能复用同一份页面通过 watch 观战。",
                        "stance_tag": "rebuttal",
                        "wait_seconds": 10,
                    },
                )
                tb.join(timeout=10)
                self.assertFalse(tb.is_alive())
                self.assertEqual(a2["status"], "CONCLUDED")

                transcript = Path(a2["transcript_path"]).read_text(encoding="utf-8")
                self.assertIn("Gemini 4 Neon", transcript)
                self.assertIn("Hydrogen", transcript)
                self.assertIn("Chat Duel 辩论纪要", transcript)
            finally:
                win_a.close()
                win_b.close()


if __name__ == "__main__":
    unittest.main()
