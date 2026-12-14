"""MCP tool schemas, strict parameter parsers, annotations, and handlers backed by DuelStore."""

from __future__ import annotations

import threading
from typing import Any, Callable

from .store import (
    DEFAULT_MAX_ROUNDS,
    DEFAULT_WAIT_SECONDS,
    MAX_WAIT_SECONDS,
    MIN_WAIT_SECONDS,
    VALID_OUTCOMES,
    VALID_STANCE_TAGS,
    DuelStore,
)

SERVER_INSTRUCTIONS = (
    "chat-duel-mcp connects two live AI chat sessions (e.g., two Antigravity windows, "
    "or Antigravity vs Codex/Cursor/Windsurf/Gemini CLI) so they can debate directly using their own "
    "full conversation context without manual copy-pasting.\n"
    "Protocol rules:\n"
    "1. Always call join_duel first and remember the returned assigned_participant_id.\n"
    "2. Never modify project files during a debate; treat the debate phase as read-only.\n"
    "3. Avoid sycophancy: do not blindly agree or merge conflicting designs just to be polite. "
    "Use concrete evidence from your session context or workspace files.\n"
    "4. If wait_for_peer or send_and_wait returns status='PEER_THINKING', call wait_for_peer again "
    "(up to ~8 times) while your peer is still reasoning.\n"
    "5. Stop immediately when status='CONCLUDED' or call conclude_duel once consensus is reached or max_rounds is hit."
)


def _require_str(args: dict[str, Any], key: str) -> str:
    if key not in args or args[key] is None:
        raise ValueError(f"Missing required parameter '{key}'.")
    val = args[key]
    if not isinstance(val, str):
        raise ValueError(f"Parameter '{key}' must be a string, got {type(val).__name__}.")
    if not val.strip():
        raise ValueError(f"Parameter '{key}' must not be empty.")
    return val


def _optional_str(args: dict[str, Any], key: str, default: str | None = "") -> str | None:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if not isinstance(val, str):
        raise ValueError(f"Parameter '{key}' must be a string, got {type(val).__name__}.")
    return val


def _parse_bool(args: dict[str, Any], key: str, default: bool = False) -> bool:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        lowered = val.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    raise ValueError(f"Parameter '{key}' must be a boolean (true/false), got {val!r}.")


def _parse_int(args: dict[str, Any], key: str, default: int | None = None) -> int | None:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if isinstance(val, bool):
        raise ValueError(f"Parameter '{key}' must be an integer, got boolean.")
    if isinstance(val, int):
        return val
    if isinstance(val, str) and val.strip():
        try:
            return int(val.strip())
        except ValueError:
            pass
    raise ValueError(f"Parameter '{key}' must be an integer, got {val!r}.")


def _parse_points(args: dict[str, Any], key: str) -> list[str] | str | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        if not all(isinstance(item, str) for item in val):
            raise ValueError(f"Parameter '{key}' list items must all be strings.")
        return val
    raise ValueError(f"Parameter '{key}' must be a list of strings (or a string), got {type(val).__name__}.")


ToolHandler = Callable[[dict[str, Any], threading.Event | None], dict[str, Any]]


def build_tool_registry(store: DuelStore) -> tuple[list[dict[str, Any]], dict[str, ToolHandler]]:
    """Return (tool_definitions, tool_handlers) for the MCP server."""

    definitions: list[dict[str, Any]] = [
        {
            "name": "join_duel",
            "description": (
                "Join (or auto-create) a live debate room shared with another AI session window. "
                "Always call this first and use the returned assigned_participant_id in all subsequent calls. "
                "Supports Unicode/Chinese room names. Setting reset=true automatically archives non-empty previous transcripts before resetting."
            ),
            "annotations": {
                "title": "Join Duel Room",
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": False,
                "openWorldHint": False,
            },
            "inputSchema": {
                "type": "object",
                "properties": {
                    "room_id": {
                        "type": "string",
                        "description": "Shared room identifier agreed across windows (e.g. '1', 'auth-refactor', '架构评审').",
                    },
                    "participant_id": {
                        "type": "string",
                        "description": (
                            "Optional preferred name (e.g. 'plan-a', 'window-b', 'codex'). "
                            "Omit or pass 'auto' to auto-assign a unique seat; collisions are auto-disambiguated unless rejoin=true."
                        ),
                    },
                    "topic": {
                        "type": "string",
                        "description": "Short description of the question or competing proposals being debated.",
                    },
                    "stance": {
                        "type": "string",
                        "description": "One-sentence summary of your session's current proposal or position.",
                    },
                    "client_label": {
                        "type": "string",
                        "description": "Optional client name (e.g. 'antigravity', 'cursor', 'codex', 'windsurf', 'gemini-cli').",
                    },
                    "max_rounds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "default": DEFAULT_MAX_ROUNDS,
                        "description": "Maximum debate rounds per participant before forcing conclusion (default: 4).",
                    },
                    "reset": {
                        "type": "boolean",
                        "default": False,
                        "description": "Set true to archive any existing transcript and start fresh with the same room_id.",
                    },
                    "rejoin": {
                        "type": "boolean",
                        "default": False,
                        "description": "Set true to reclaim an existing participant_id in the same room.",
                    },
                },
                "required": ["room_id"],
            },
        },
        {
            "name": "send_and_wait",
            "description": (
                "Post your argument or rebuttal to the duel room and wait up to wait_seconds (default 25s) "
                "for the peer session to reply. Returns PEER_REPLIED, PEER_THINKING, ROUND_LIMIT_REACHED, or CONCLUDED."
            ),
            "annotations": {
                "title": "Send Argument And Wait",
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": False,
                "openWorldHint": False,
            },
            "inputSchema": {
                "type": "object",
                "properties": {
                    "room_id": {
                        "type": "string",
                        "description": "Shared room identifier.",
                    },
                    "participant_id": {
                        "type": "string",
                        "description": "Exact assigned_participant_id returned by join_duel.",
                    },
                    "message": {
                        "type": "string",
                        "description": "Your focused technical argument, critique, or counter-proposal.",
                    },
                    "stance_tag": {
                        "type": "string",
                        "enum": list(VALID_STANCE_TAGS),
                        "default": "rebuttal",
                        "description": "Role of this turn in the debate.",
                    },
                    "agreements": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Specific points from the peer you genuinely accept (leave empty if none).",
                    },
                    "objections": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Specific flaws, risks, or unresolved objections you still challenge.",
                    },
                    "wait_seconds": {
                        "type": "integer",
                        "minimum": MIN_WAIT_SECONDS,
                        "maximum": MAX_WAIT_SECONDS,
                        "default": DEFAULT_WAIT_SECONDS,
                        "description": "Seconds to block waiting for peer reply before returning PEER_THINKING (1-45s, default 25s).",
                    },
                },
                "required": ["room_id", "participant_id", "message"],
            },
        },
        {
            "name": "wait_for_peer",
            "description": (
                "Wait up to wait_seconds (default 25s) for the peer session to post a message or conclude the duel. "
                "Use this when responding second at the start, or to continue waiting after receiving PEER_THINKING."
            ),
            "annotations": {
                "title": "Wait For Peer",
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": False,
                "openWorldHint": False,
            },
            "inputSchema": {
                "type": "object",
                "properties": {
                    "room_id": {
                        "type": "string",
                        "description": "Shared room identifier.",
                    },
                    "participant_id": {
                        "type": "string",
                        "description": "Exact assigned_participant_id returned by join_duel.",
                    },
                    "wait_seconds": {
                        "type": "integer",
                        "minimum": MIN_WAIT_SECONDS,
                        "maximum": MAX_WAIT_SECONDS,
                        "default": DEFAULT_WAIT_SECONDS,
                        "description": "Seconds to wait before returning PEER_THINKING (1-45s, default 25s).",
                    },
                },
                "required": ["room_id", "participant_id"],
            },
        },
        {
            "name": "conclude_duel",
            "description": (
                "Conclude the debate room with an explicit outcome and structured verdict. "
                "Automatically exports a Markdown transcript and signals the peer session to exit cleanly."
            ),
            "annotations": {
                "title": "Conclude Duel",
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
            "inputSchema": {
                "type": "object",
                "properties": {
                    "room_id": {
                        "type": "string",
                        "description": "Shared room identifier.",
                    },
                    "participant_id": {
                        "type": "string",
                        "description": "Exact assigned_participant_id returned by join_duel.",
                    },
                    "outcome": {
                        "type": "string",
                        "enum": list(VALID_OUTCOMES),
                        "description": "Final result: 'consensus', 'conceded', 'deadlock', or 'max_rounds'.",
                    },
                    "verdict": {
                        "type": "string",
                        "description": (
                            "Clear final summary: winning/agreed solution, key reasons, accepted trade-offs, "
                            "and any unresolved disagreements requiring human decision."
                        ),
                    },
                },
                "required": ["room_id", "participant_id", "outcome", "verdict"],
            },
        },
        {
            "name": "get_duel_status",
            "description": "Inspect a room's participants, current round, messages, and transcript path without waiting.",
            "annotations": {
                "title": "Get Duel Status",
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
            "inputSchema": {
                "type": "object",
                "properties": {
                    "room_id": {
                        "type": "string",
                        "description": "Shared room identifier.",
                    },
                    "include_messages": {
                        "type": "boolean",
                        "default": True,
                        "description": "Include full message log (default true).",
                    },
                },
                "required": ["room_id"],
            },
        },
        {
            "name": "list_duels",
            "description": "List recent or active duel rooms on this machine.",
            "annotations": {
                "title": "List Duels",
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100,
                        "default": 20,
                    },
                    "status": {
                        "type": "string",
                        "enum": ["open", "active", "concluded"],
                        "description": "Optional status filter.",
                    },
                },
            },
        },
    ]

    def _join_duel(args: dict[str, Any], _cancel: threading.Event | None) -> dict[str, Any]:
        return store.join_room(
            room_id=_require_str(args, "room_id"),
            participant_id=_optional_str(args, "participant_id", default=None),
            topic=_optional_str(args, "topic", default="") or "",
            stance=_optional_str(args, "stance", default="") or "",
            client_label=_optional_str(args, "client_label", default="") or "",
            max_rounds=_parse_int(args, "max_rounds", default=None),
            reset=_parse_bool(args, "reset", default=False),
            rejoin=_parse_bool(args, "rejoin", default=False),
        )

    def _send_and_wait(args: dict[str, Any], cancel: threading.Event | None) -> dict[str, Any]:
        wait_secs = _parse_int(args, "wait_seconds", default=DEFAULT_WAIT_SECONDS)
        assert wait_secs is not None
        return store.send_and_wait(
            room_id=_require_str(args, "room_id"),
            participant_id=_require_str(args, "participant_id"),
            message=_require_str(args, "message"),
            stance_tag=_optional_str(args, "stance_tag", default="rebuttal") or "rebuttal",
            agreements=_parse_points(args, "agreements"),
            objections=_parse_points(args, "objections"),
            wait_seconds=wait_secs,
            cancel_event=cancel,
        )

    def _wait_for_peer(args: dict[str, Any], cancel: threading.Event | None) -> dict[str, Any]:
        wait_secs = _parse_int(args, "wait_seconds", default=DEFAULT_WAIT_SECONDS)
        assert wait_secs is not None
        return store.wait_for_peer(
            room_id=_require_str(args, "room_id"),
            participant_id=_require_str(args, "participant_id"),
            wait_seconds=wait_secs,
            cancel_event=cancel,
        )

    def _conclude_duel(args: dict[str, Any], _cancel: threading.Event | None) -> dict[str, Any]:
        return store.conclude_room(
            room_id=_require_str(args, "room_id"),
            participant_id=_require_str(args, "participant_id"),
            outcome=_require_str(args, "outcome"),
            verdict=_require_str(args, "verdict"),
        )

    def _get_duel_status(args: dict[str, Any], _cancel: threading.Event | None) -> dict[str, Any]:
        return store.get_status(
            room_id=_require_str(args, "room_id"),
            include_messages=_parse_bool(args, "include_messages", default=True),
        )

    def _list_duels(args: dict[str, Any], _cancel: threading.Event | None) -> dict[str, Any]:
        limit = _parse_int(args, "limit", default=20)
        assert limit is not None
        status = _optional_str(args, "status", default=None)
        rooms = store.list_rooms(limit=limit, status_filter=status)
        return {"rooms": rooms, "count": len(rooms)}

    handlers: dict[str, ToolHandler] = {
        "join_duel": _join_duel,
        "send_and_wait": _send_and_wait,
        "wait_for_peer": _wait_for_peer,
        "conclude_duel": _conclude_duel,
        "get_duel_status": _get_duel_status,
        "list_duels": _list_duels,
    }
    return definitions, handlers
