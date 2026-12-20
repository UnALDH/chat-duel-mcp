"""Zero-dependency, dual-pool concurrent MCP stdio JSON-RPC 2.0 server with MCP App UI resources."""

from __future__ import annotations

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TextIO

from . import __version__
from .store import DuelStore
from .tools import (
    BLOCKING_TOOL_NAMES,
    OVERVIEW_MIME_TYPE,
    OVERVIEW_RESOURCE_URI,
    SERVER_INSTRUCTIONS,
    ToolExecutionResult,
    build_tool_registry,
    load_overview_html,
)

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]


class StdioMCPServer:
    """Spec-compliant MCP server over newline-delimited JSON-RPC 2.0 stdio.

    - Lightweight protocol calls (initialize, ping, tools/list, resources/list, resources/read)
      execute inline on the stdin reader thread (<1ms latency).
    - Fast tools (duel_overview, join_duel, conclude_duel, get_duel_status, list_duels) run on
      a dedicated fast_executor(4) so 1.5s live overview polling is never starved.
    - Blocking relay tools (wait_for_peer, send_and_wait) run on a dedicated wait_executor(16).
    """

    def __init__(
        self,
        store: DuelStore,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
        fast_workers: int = 4,
        wait_workers: int = 16,
    ) -> None:
        self.store = store
        self.definitions, self.handlers = build_tool_registry(store)
        self.stdin = stdin if stdin is not None else sys.stdin
        self.stdout = stdout if stdout is not None else sys.stdout
        self.stderr = stderr if stderr is not None else sys.stderr
        self._fast_workers = max(1, int(fast_workers))
        self._wait_workers = max(1, int(wait_workers))

        self._stdout_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._active_cancels: dict[Any, threading.Event] = {}
        self._cancelled_ids: set[Any] = set()
        self._shutdown_event = threading.Event()

        for stream in (self.stdin, self.stdout, self.stderr):
            reconfigure = getattr(stream, "reconfigure", None)
            if callable(reconfigure):
                try:
                    reconfigure(encoding="utf-8", errors="replace")
                except Exception:
                    pass

    def serve_forever(self) -> None:
        fast_pool = ThreadPoolExecutor(max_workers=self._fast_workers, thread_name_prefix="chat-duel-fast")
        wait_pool = ThreadPoolExecutor(max_workers=self._wait_workers, thread_name_prefix="chat-duel-wait")
        try:
            for raw_line in self.stdin:
                line = raw_line.strip()
                if not line:
                    continue
                self._dispatch_raw_line(line, fast_pool, wait_pool)
        finally:
            self._trigger_shutdown()
            fast_pool.shutdown(wait=True)
            wait_pool.shutdown(wait=True)

    def _trigger_shutdown(self) -> None:
        self._shutdown_event.set()
        with self._state_lock:
            for ev in self._active_cancels.values():
                ev.set()

    def _dispatch_raw_line(
        self,
        line: str,
        fast_pool: ThreadPoolExecutor,
        wait_pool: ThreadPoolExecutor,
    ) -> None:
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            self._write_message(self._error_response(None, -32700, f"Parse error: {exc}"))
            return

        if not isinstance(request, dict):
            self._write_message(self._error_response(None, -32600, "Invalid Request: expected JSON object."))
            return

        method = request.get("method")
        req_id = request.get("id")
        params = request.get("params")
        is_notification = "id" not in request or req_id is None

        if not isinstance(method, str):
            if not is_notification:
                self._write_message(self._error_response(req_id, -32600, "Invalid Request: missing method."))
            return

        if method == "notifications/cancelled":
            self._handle_cancelled_notification(params if isinstance(params, dict) else {})
            return

        if method.startswith("notifications/"):
            return

        if method == "tools/call":
            if is_notification:
                return
            self._submit_tool_call(req_id, params if isinstance(params, dict) else {}, fast_pool, wait_pool)
            return

        response = self.handle_request(request)
        if response is not None:
            self._write_message(response)

    def _handle_cancelled_notification(self, params: dict[str, Any]) -> None:
        target_id = params.get("requestId")
        if not isinstance(target_id, (str, int)) or isinstance(target_id, bool):
            return
        # Only track cancellation for currently active requests to avoid leaking late cancel IDs.
        with self._state_lock:
            ev = self._active_cancels.get(target_id)
            if ev is not None:
                self._cancelled_ids.add(target_id)
                ev.set()

    def _submit_tool_call(
        self,
        req_id: Any,
        params: dict[str, Any],
        fast_pool: ThreadPoolExecutor,
        wait_pool: ThreadPoolExecutor,
    ) -> None:
        if not isinstance(req_id, (str, int)) or isinstance(req_id, bool):
            self._write_message(self._error_response(None, -32600, "Invalid Request: id must be a string or integer."))
            return
        validation_error = self._validate_tool_call_params(params)
        if validation_error is not None:
            self._write_message(self._error_response(req_id, -32602, validation_error))
            return

        tool_name = str(params["name"])
        pool = wait_pool if tool_name in BLOCKING_TOOL_NAMES else fast_pool

        cancel_event = threading.Event()
        with self._state_lock:
            if self._shutdown_event.is_set():
                return
            self._active_cancels[req_id] = cancel_event

        def _worker() -> None:
            try:
                result = self._execute_tool_call(params, cancel_event)
                with self._state_lock:
                    was_cancelled = (
                        cancel_event.is_set()
                        or req_id in self._cancelled_ids
                        or self._shutdown_event.is_set()
                    )
                if not was_cancelled:
                    self._write_message({"jsonrpc": "2.0", "id": req_id, "result": result})
            except Exception as exc:
                with self._state_lock:
                    was_cancelled = (
                        cancel_event.is_set()
                        or req_id in self._cancelled_ids
                        or self._shutdown_event.is_set()
                    )
                if not was_cancelled:
                    self._write_message(self._error_response(req_id, -32603, f"Internal error: {exc}"))
            finally:
                with self._state_lock:
                    self._active_cancels.pop(req_id, None)
                    self._cancelled_ids.discard(req_id)

        pool.submit(_worker)

    def handle_raw_line(self, line: str) -> dict[str, Any] | None:
        """Synchronous helper for single-request handling in unit tests."""
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            return self._error_response(None, -32700, f"Parse error: {exc}")

        if not isinstance(request, dict):
            return self._error_response(None, -32600, "Invalid Request: expected JSON object.")

        return self.handle_request(request)

    def handle_request(self, request: dict[str, Any]) -> dict[str, Any] | None:
        req_id = request.get("id")
        method = request.get("method")
        params = request.get("params")

        if not isinstance(method, str):
            if req_id is None:
                return None
            return self._error_response(req_id, -32600, "Invalid Request: missing method.")

        is_notification = "id" not in request or req_id is None
        if method == "notifications/cancelled":
            self._handle_cancelled_notification(params if isinstance(params, dict) else {})
            return None
        if method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                result = self._handle_initialize(params if isinstance(params, dict) else {})
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.definitions}
            elif method == "tools/call":
                p_dict = params if isinstance(params, dict) else {}
                validation_error = self._validate_tool_call_params(p_dict)
                if validation_error is not None:
                    return None if is_notification else self._error_response(req_id, -32602, validation_error)
                result = self._execute_tool_call(p_dict, None)
            elif method == "resources/list":
                result = self._handle_resources_list()
            elif method == "resources/read":
                p_dict = params if isinstance(params, dict) else {}
                uri = p_dict.get("uri")
                if not isinstance(uri, str) or uri != OVERVIEW_RESOURCE_URI:
                    return None if is_notification else self._error_response(req_id, -32602, f"Unknown resource URI: {uri!r}")
                result = self._handle_resources_read(uri)
            elif method == "prompts/list":
                result = {"prompts": []}
            else:
                if is_notification:
                    return None
                return self._error_response(req_id, -32601, f"Method not found: {method}")
        except Exception as exc:
            if is_notification:
                return None
            return self._error_response(req_id, -32603, f"Internal error: {exc}")

        if is_notification:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": result,
        }

    def _handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = str(params.get("protocolVersion") or "")
        version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
        return {
            "protocolVersion": version,
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"listChanged": False},
            },
            "serverInfo": {
                "name": "chat-duel-mcp",
                "version": __version__,
            },
            "instructions": SERVER_INSTRUCTIONS,
        }

    @staticmethod
    def _handle_resources_list() -> dict[str, Any]:
        return {
            "resources": [
                {
                    "uri": OVERVIEW_RESOURCE_URI,
                    "name": "Chat Duel Live Overview",
                    "description": "Interactive live debate viewer for Chat Duel rooms (Antigravity MCP App).",
                    "mimeType": OVERVIEW_MIME_TYPE,
                    "_meta": {
                        "ui": {
                            "prefersBorder": False,
                        }
                    },
                }
            ]
        }

    @staticmethod
    def _handle_resources_read(uri: str) -> dict[str, Any]:
        html = load_overview_html()
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": OVERVIEW_MIME_TYPE,
                    "text": html,
                    "_meta": {
                        "ui": {
                            "prefersBorder": False,
                        }
                    },
                }
            ]
        }

    def _validate_tool_call_params(self, params: dict[str, Any]) -> str | None:
        name = params.get("name")
        if not isinstance(name, str) or name not in self.handlers:
            return f"Unknown tool: {name!r}"
        arguments = params.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            return "Tool 'arguments' must be a JSON object."
        return None

    def _execute_tool_call(self, params: dict[str, Any], cancel_event: threading.Event | None) -> dict[str, Any]:
        name = str(params["name"])
        arguments = params.get("arguments") or {}
        try:
            payload = self.handlers[name](arguments, cancel_event)
            if isinstance(payload, ToolExecutionResult):
                resp: dict[str, Any] = {
                    "content": [{"type": "text", "text": payload.text}],
                    "isError": False,
                }
                if payload.structured_content is not None:
                    resp["structuredContent"] = payload.structured_content
                return resp
            return {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                "isError": False,
            }
        except Exception as exc:
            return {
                "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                "isError": True,
            }

    def _write_message(self, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False)
        with self._stdout_lock:
            try:
                self.stdout.write(encoded + "\n")
                self.stdout.flush()
            except (BrokenPipeError, OSError):
                self._trigger_shutdown()

    @staticmethod
    def _error_response(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        }
