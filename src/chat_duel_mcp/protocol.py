"""Zero-dependency, concurrent MCP stdio JSON-RPC 2.0 server."""

from __future__ import annotations

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TextIO

from . import __version__
from .store import DuelStore
from .tools import SERVER_INSTRUCTIONS, build_tool_registry

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]


class StdioMCPServer:
    """Spec-compliant MCP server over newline-delimited JSON-RPC 2.0 stdio.

    Lightweight protocol methods (initialize, ping, tools/list, etc.) execute inline
    on the stdin reader thread so pings and cancellations never stall behind blocking
    wait_for_peer calls. Tool execution runs on a bounded worker pool with synchronized
    stdout writes, per-request cancellation events, and clean EOF shutdown.
    """

    def __init__(
        self,
        store: DuelStore,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
        max_workers: int = 4,
    ) -> None:
        self.store = store
        self.definitions, self.handlers = build_tool_registry(store)
        self.stdin = stdin if stdin is not None else sys.stdin
        self.stdout = stdout if stdout is not None else sys.stdout
        self.stderr = stderr if stderr is not None else sys.stderr
        self._max_workers = max(1, int(max_workers))

        self._stdout_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._active_cancels: dict[Any, threading.Event] = {}
        self._cancelled_ids: set[Any] = set()
        self._shutdown_event = threading.Event()

        # Ensure UTF-8 encoding on Windows pipes so non-ASCII text (e.g. Chinese/emoji) never garbles.
        for stream in (self.stdin, self.stdout, self.stderr):
            reconfigure = getattr(stream, "reconfigure", None)
            if callable(reconfigure):
                try:
                    reconfigure(encoding="utf-8", errors="replace")
                except Exception:
                    pass

    def serve_forever(self) -> None:
        executor = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="chat-duel-worker")
        try:
            for raw_line in self.stdin:
                line = raw_line.strip()
                if not line:
                    continue
                self._dispatch_raw_line(line, executor)
        finally:
            self._trigger_shutdown()
            executor.shutdown(wait=True)

    def _trigger_shutdown(self) -> None:
        self._shutdown_event.set()
        with self._state_lock:
            for ev in self._active_cancels.values():
                ev.set()

    def _dispatch_raw_line(self, line: str, executor: ThreadPoolExecutor) -> None:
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

        # Dispatch potentially blocking tools/call requests on the worker pool.
        if method == "tools/call":
            if is_notification:
                return
            self._submit_tool_call(req_id, params if isinstance(params, dict) else {}, executor)
            return

        # Lightweight protocol methods respond inline immediately so ping/list never queue behind waits.
        response = self.handle_request(request)
        if response is not None:
            self._write_message(response)

    def _handle_cancelled_notification(self, params: dict[str, Any]) -> None:
        target_id = params.get("requestId")
        if target_id is None:
            return
        with self._state_lock:
            self._cancelled_ids.add(target_id)
            ev = self._active_cancels.get(target_id)
            if ev is not None:
                ev.set()

    def _submit_tool_call(self, req_id: Any, params: dict[str, Any], executor: ThreadPoolExecutor) -> None:
        # Validate tool name and argument container immediately per MCP JSON-RPC -32602 rules.
        validation_error = self._validate_tool_call_params(params)
        if validation_error is not None:
            self._write_message(self._error_response(req_id, -32602, validation_error))
            return

        cancel_event = threading.Event()
        with self._state_lock:
            if req_id in self._cancelled_ids or self._shutdown_event.is_set():
                self._cancelled_ids.discard(req_id)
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

        executor.submit(_worker)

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
                result = {"resources": []}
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
            },
            "serverInfo": {
                "name": "chat-duel-mcp",
                "version": __version__,
            },
            "instructions": SERVER_INSTRUCTIONS,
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
