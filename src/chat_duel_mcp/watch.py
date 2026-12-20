"""Zero-dependency, loopback-only local HTTP live overview viewer (`python server.py watch`)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlparse

from .i18n import AVAILABLE_LOCALES, get_ui_strings, resolve_locale
from .store import DuelStore, RoomNotFoundError, _safe_filename_stem, normalize_room_id, resolve_default_db_path, utc_now_iso
from .tools import load_overview_html

_WATCH_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "connect-src 'self'; "
    "img-src data: blob:; "
    "font-src data:; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "object-src 'none';"
)

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def _is_allowed_host(host_header: str | None, bound_port: int) -> bool:
    if not host_header:
        return False
    host = host_header.strip().lower()
    allowed = {
        "127.0.0.1",
        f"127.0.0.1:{bound_port}",
        "localhost",
        f"localhost:{bound_port}",
        "[::1]",
        f"[::1]:{bound_port}",
    }
    return host in allowed


def _parse_query_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in _TRUE_VALUES


def _empty_snapshot(locale: str | None = None, host_locale: str | None = None) -> dict[str, Any]:
    resolved = resolve_locale(explicit_locale=locale, host_locale=host_locale)
    return {
        "room": None,
        "rooms": [],
        "participants": [],
        "messages": [],
        "addenda": [],
        "markdown": "",
        "truncated": False,
        "resolved_locale": resolved,
        "available_locales": list(AVAILABLE_LOCALES),
        "ui_strings": get_ui_strings(resolved),
        "server_time": utc_now_iso(),
    }


def _safe_ascii_filename(stem: str) -> str:
    ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip(".-")
    return f"{ascii_stem or 'chat-duel'}.md"


def _is_missing_schema_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "no such table" in msg or "no such column" in msg


def create_watch_server(
    db_path: Path | None = None,
    port: int = 0,
) -> tuple[ThreadingHTTPServer, int]:
    """Create a loopback-only ThreadingHTTPServer bound to 127.0.0.1:<port>."""
    target_db = resolve_default_db_path(db_path)
    store_lock = threading.Lock()
    cached_store: DuelStore | None = None
    cached_file_id: tuple[int, int] | None = None

    def _get_readonly_store() -> DuelStore | None:
        nonlocal cached_store, cached_file_id
        try:
            st = os.stat(target_db)
        except FileNotFoundError:
            with store_lock:
                cached_store = None
                cached_file_id = None
            return None

        file_id = (st.st_dev, st.st_ino)
        with store_lock:
            if cached_store is None or cached_file_id != file_id:
                cached_store = DuelStore(db_path=target_db, readonly=True)
                cached_file_id = file_id
            return cached_store

    class WatchHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_bytes(
            self,
            code: int,
            content_type: str,
            body: bytes,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            try:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(code, "application/json; charset=utf-8", body)

        def do_GET(self) -> None:  # noqa: N802
            bound_port = int(self.server.server_address[1])
            if not _is_allowed_host(self.headers.get("Host"), bound_port):
                self._send_bytes(403, "text/plain; charset=utf-8", b"Forbidden: invalid Host header.")
                return

            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                html = load_overview_html().encode("utf-8")
                self._send_bytes(
                    200,
                    "text/html; charset=utf-8",
                    html,
                    extra_headers={"Content-Security-Policy": _WATCH_CSP},
                )
                return

            if parsed.path == "/api/overview":
                qs = parse_qs(parsed.query)
                room_id = (qs.get("room_id") or [None])[0]
                locale = (qs.get("locale") or [None])[0]
                host_locale = (qs.get("host_locale") or [None])[0]
                include_markdown = _parse_query_bool((qs.get("include_markdown") or [None])[0], default=False)
                try:
                    if room_id and room_id.strip():
                        room_id = normalize_room_id(room_id)
                    store = _get_readonly_store()
                    if store is None:
                        payload = _empty_snapshot(locale=locale, host_locale=host_locale)
                    else:
                        try:
                            payload = store.get_overview_snapshot(
                                room_id=room_id,
                                locale=locale,
                                host_locale=host_locale,
                                include_markdown=include_markdown,
                            )
                        except sqlite3.OperationalError as exc:
                            if not _is_missing_schema_error(exc):
                                raise
                            payload = _empty_snapshot(locale=locale, host_locale=host_locale)
                    self._send_json(200, payload)
                except RoomNotFoundError as exc:
                    self._send_json(404, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            if parsed.path == "/api/transcript":
                qs = parse_qs(parsed.query)
                room_id = (qs.get("room_id") or [None])[0]
                locale = (qs.get("locale") or [None])[0]
                host_locale = (qs.get("host_locale") or [None])[0]
                download = _parse_query_bool((qs.get("download") or [None])[0], default=False)
                if not room_id or not room_id.strip():
                    self._send_json(400, {"error": "Missing required query parameter 'room_id'."})
                    return
                try:
                    room_id = normalize_room_id(room_id)
                    store = _get_readonly_store()
                    if store is None:
                        raise RoomNotFoundError(f"Room '{room_id}' does not exist.")
                    snapshot = store.get_overview_snapshot(
                        room_id=room_id,
                        locale=locale,
                        host_locale=host_locale,
                        include_markdown=True,
                        max_payload_bytes=0,
                    )
                    md_bytes = str(snapshot.get("markdown") or "").encode("utf-8")
                    extra_headers: dict[str, str] = {}
                    if download:
                        stem = _safe_filename_stem(str(snapshot["room"]["room_id"]))
                        ascii_name = _safe_ascii_filename(stem)
                        utf8_name = quote(f"{stem}.md", safe="")
                        extra_headers["Content-Disposition"] = (
                            f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}"
                        )
                    self._send_bytes(200, "text/markdown; charset=utf-8", md_bytes, extra_headers=extra_headers)
                except RoomNotFoundError as exc:
                    self._send_json(404, {"error": str(exc)})
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                except Exception as exc:
                    self._send_json(500, {"error": str(exc)})
                return

            self._send_bytes(404, "text/plain; charset=utf-8", b"Not Found")

    server = ThreadingHTTPServer(("127.0.0.1", int(port)), WatchHandler)
    actual_port = int(server.server_address[1])
    return server, actual_port


def build_watch_url(port: int, room_id: str | None = None, locale: str | None = None) -> str:
    params: dict[str, str] = {}
    if room_id:
        params["room"] = room_id
    if locale:
        params["lang"] = locale
    query = f"?{urlencode(params)}" if params else ""
    return f"http://127.0.0.1:{port}/{query}"


def run_watch_server(
    db_path: Path | None = None,
    room_id: str | None = None,
    port: int = 0,
    locale: str | None = None,
    open_browser: bool = False,
) -> int:
    server, actual_port = create_watch_server(db_path=db_path, port=port)
    url = build_watch_url(actual_port, room_id=room_id, locale=locale)
    print(f"Chat Duel Live Overview running at: {url}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped Chat Duel Live Overview.")
    finally:
        server.server_close()
    return 0
