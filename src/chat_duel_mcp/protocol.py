"""Zero-dependency MCP stdio JSON-RPC 2.0 server."""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from . import __version__
from .store import DuelStore
from .tools import SERVER_INSTRUCTIONS, build_tool_registry

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_PROTOCOL_VERSION = "2025-03-26"


class StdioMCPServer:
    """Minimal, spec-compliant MCP server over newline-delimited JSON-RPC 2.0 stdio."""

    def __init__(
        self,
        store: DuelStore,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
    ) -> None:
        self.store = store
        self.definitions, self.handlers = build_tool_registry(store)
        self.stdin = stdin if stdin is not None else sys.stdin
        self.stdout = stdout if stdout is not None else sys.stdout
        self.stderr = stderr if stderr is not None else sys.stderr

        # Ensure UTF-8 encoding on Windows pipes so non-ASCII languages (e.g. Chinese) never garble.
        for stream in (self.stdin, self.stdout, self.stderr):
            reconfigure = getattr(stream, "reconfigure", None)
            if callable(reconfigure):
                try:
                    reconfigure(encoding="utf-8", errors="replace")
                except Exception:
                    pass

    def serve_forever(self) -> None:
        for raw_line in self.stdin:
            line = raw_line.strip()
            if not line:
                continue
            response = self.handle_raw_line(line)
            if response is not None:
                self._write_message(response)

    def handle_raw_line(self, line: str) -> dict[str, Any] | None:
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

        # Notifications have no "id" and must never produce a JSON-RPC response.
        is_notification = "id" not in request or req_id is None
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
                result = self._handle_tool_call(params if isinstance(params, dict) else {})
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
        version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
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

    def _handle_tool_call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments")
        if not isinstance(name, str) or name not in self.handlers:
            return {
                "content": [{"type": "text", "text": json.dumps({"error": f"Unknown tool: {name}"}, ensure_ascii=False)}],
                "isError": True,
            }
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return {
                "content": [{"type": "text", "text": json.dumps({"error": "Tool arguments must be an object."}, ensure_ascii=False)}],
                "isError": True,
            }

        try:
            payload = self.handlers[name](arguments)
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
        self.stdout.write(encoded + "\n")
        self.stdout.flush()

    @staticmethod
    def _error_response(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        }
