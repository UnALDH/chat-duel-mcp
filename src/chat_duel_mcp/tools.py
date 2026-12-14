"""MCP tool schemas and handlers backed by DuelStore."""

from __future__ import annotations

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
    "chat-duel-mcp connects two or more live AI chat sessions (e.g., two Antigravity windows, "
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


def build_tool_registry(store: DuelStore) -> tuple[list[dict[str, Any]], dict[str, Callable[[dict[str, Any]], dict[str, Any]]]]:
    """Return (tool_definitions, tool_handlers) for the MCP server."""

    definitions: list[dict[str, Any]] = [
        {
            "name": "join_duel",
            "description": (
                "Join (or auto-create) a live debate room shared with another AI session window. "
                "Always call this first and use the returned assigned_participant_id in all subsequent calls."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "room_id": {
                        "type": "string",
                        "description": "Shared room identifier agreed across windows (e.g. '1', 'auth-refactor').",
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
                        "description": "Maximum debate rounds before forcing conclusion (default: 4).",
                    },
                    "reset": {
                        "type": "boolean",
                        "default": False,
                        "description": "Set true to wipe an old/concluded room and start fresh with the same room_id.",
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

    def _join_duel(args: dict[str, Any]) -> dict[str, Any]:
        return store.join_room(
            room_id=str(args["room_id"]),
            participant_id=args.get("participant_id"),
            topic=str(args.get("topic") or ""),
            stance=str(args.get("stance") or ""),
            client_label=str(args.get("client_label") or ""),
            max_rounds=args.get("max_rounds"),
            reset=bool(args.get("reset", False)),
            rejoin=bool(args.get("rejoin", False)),
        )

    def _send_and_wait(args: dict[str, Any]) -> dict[str, Any]:
        return store.send_and_wait(
            room_id=str(args["room_id"]),
            participant_id=str(args["participant_id"]),
            message=str(args["message"]),
            stance_tag=str(args.get("stance_tag") or "rebuttal"),
            agreements=args.get("agreements"),
            objections=args.get("objections"),
            wait_seconds=int(args.get("wait_seconds", DEFAULT_WAIT_SECONDS)),
        )

    def _wait_for_peer(args: dict[str, Any]) -> dict[str, Any]:
        return store.wait_for_peer(
            room_id=str(args["room_id"]),
            participant_id=str(args["participant_id"]),
            wait_seconds=int(args.get("wait_seconds", DEFAULT_WAIT_SECONDS)),
        )

    def _conclude_duel(args: dict[str, Any]) -> dict[str, Any]:
        return store.conclude_room(
            room_id=str(args["room_id"]),
            participant_id=str(args["participant_id"]),
            outcome=str(args["outcome"]),
            verdict=str(args["verdict"]),
        )

    def _get_duel_status(args: dict[str, Any]) -> dict[str, Any]:
        return store.get_status(
            room_id=str(args["room_id"]),
            include_messages=bool(args.get("include_messages", True)),
        )

    def _list_duels(args: dict[str, Any]) -> dict[str, Any]:
        rooms = store.list_rooms(
            limit=int(args.get("limit", 20)),
            status_filter=args.get("status"),
        )
        return {"rooms": rooms, "count": len(rooms)}

    handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
        "join_duel": _join_duel,
        "send_and_wait": _send_and_wait,
        "wait_for_peer": _wait_for_peer,
        "conclude_duel": _conclude_duel,
        "get_duel_status": _get_duel_status,
        "list_duels": _list_duels,
    }
    return definitions, handlers
