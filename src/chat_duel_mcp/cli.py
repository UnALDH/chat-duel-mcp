"""Command-line interface for chat-duel-mcp (serve, install, uninstall, status, doctor, rooms, delete, prune, transcript, watch)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .doctor import run_doctor
from .installer import get_client_specs, inspect_clients, install_client, uninstall_client
from .protocol import StdioMCPServer
from .store import DuelStore, resolve_default_db_path, resolve_default_transcripts_dir
from .watch import run_watch_server


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--db",
        type=Path,
        default=argparse.SUPPRESS,
        help="Custom SQLite DB path (overrides CHAT_DUEL_DB).",
    )

    parser = argparse.ArgumentParser(
        prog="chat-duel-mcp",
        parents=[common],
        description="Zero-dependency MCP server letting two live AI chat sessions debate directly.",
    )
    parser.add_argument("--version", action="version", version=f"chat-duel-mcp {__version__}")

    sub = parser.add_subparsers(dest="command")

    # serve (default)
    sub.add_parser("serve", parents=[common], help="Run the stdio MCP server (default if no subcommand is given).")

    # install
    supported = list(get_client_specs().keys())
    p_install = sub.add_parser("install", parents=[common], help="Configure chat-duel-mcp in one or more AI clients.")
    p_install.add_argument(
        "clients",
        nargs="+",
        choices=supported + ["all-detected"],
        help="Target client(s): " + ", ".join(supported) + ", or all-detected.",
    )
    p_install.add_argument("--no-skill", action="store_true", help="Skip installing the Antigravity SKILL.md.")

    # uninstall
    p_uninstall = sub.add_parser("uninstall", parents=[common], help="Remove chat-duel-mcp from one or more AI clients.")
    p_uninstall.add_argument("clients", nargs="+", choices=supported)

    # status
    sub.add_parser("status", parents=[common], help="Show client configuration status and database path.")

    # doctor
    sub.add_parser("doctor", parents=[common], help="Run self-diagnostics (Python, assets, SQLite WAL, configs, stdio smoke).")

    # rooms
    p_rooms = sub.add_parser("rooms", parents=[common], help="List recent duel rooms.")
    p_rooms.add_argument("--limit", type=int, default=20)
    p_rooms.add_argument("--status", choices=["open", "active", "concluded"], default=None)

    # delete
    p_del = sub.add_parser("delete", parents=[common], help="Delete a single duel room from the local database.")
    p_del.add_argument("room_id", help="Room ID to delete.")
    p_del.add_argument("--delete-transcript", action="store_true", help="Also delete the exported Markdown transcript inside transcripts_dir.")

    # prune
    p_prune = sub.add_parser("prune", parents=[common], help="Delete old concluded rooms from the local database.")
    p_prune.add_argument("--older-than", type=int, default=30, help="Delete concluded rooms older than N days (default: 30).")
    p_prune.add_argument("--include-active", action="store_true", help="Include open/active rooms older than the cutoff.")
    p_prune.add_argument("--delete-transcripts", action="store_true", help="Also delete owned Markdown transcripts.")
    p_prune.add_argument("--vacuum", action="store_true", help="Run SQLite VACUUM after pruning.")

    # transcript
    p_tr = sub.add_parser("transcript", parents=[common], help="Export and print the Markdown transcript for a room.")
    p_tr.add_argument("room_id", help="Room ID to export.")
    p_tr.add_argument("--lang", default=None, help="Optional language override (e.g. zh, en, fr).")

    # watch
    p_watch = sub.add_parser(
        "watch",
        parents=[common],
        help="Start a local read-only web overview viewer (127.0.0.1) for Cursor/Codex/Windsurf/Gemini CLI.",
    )
    p_watch.add_argument("room_id", nargs="?", default=None, help="Optional room ID to focus.")
    p_watch.add_argument("--port", type=int, default=0, help="Localhost port (default: 0 = auto free port).")
    p_watch.add_argument("--lang", default=None, help="Optional UI language override (e.g. zh, en, fr).")
    p_watch.add_argument("--open", action="store_true", help="Open the live viewer URL in your default browser.")

    return parser


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    parser = _build_parser()
    args = parser.parse_args(argv)
    cmd = args.command or "serve"
    db_arg: Path | None = getattr(args, "db", None)

    try:
        if cmd == "serve":
            store = DuelStore(db_path=db_arg)
            StdioMCPServer(store=store).serve_forever()
            return 0

        if cmd == "install":
            targets: list[str] = []
            if "all-detected" in args.clients:
                for item in inspect_clients():
                    if item["detected"]:
                        targets.append(item["client"])
                if not targets:
                    print("No supported client config directories detected. Specify a client explicitly.", file=sys.stderr)
                    return 1
            else:
                targets = args.clients

            results = [
                install_client(cid, install_skill=not args.no_skill, db_path=db_arg)
                for cid in targets
            ]
            print(json.dumps(results, ensure_ascii=False, indent=2))
            return 0

        if cmd == "uninstall":
            results = [uninstall_client(cid) for cid in args.clients]
            print(json.dumps(results, ensure_ascii=False, indent=2))
            return 0

        if cmd == "status":
            db_path = resolve_default_db_path(db_arg)
            transcripts_dir = resolve_default_transcripts_dir(db_path)
            payload = {
                "version": __version__,
                "db_path": str(db_path),
                "db_exists": db_path.exists(),
                "transcripts_dir": str(transcripts_dir),
                "clients": inspect_clients(),
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        if cmd == "doctor":
            report = run_doctor(db_path=db_arg)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["ok"] else 1

        if cmd == "rooms":
            db_path = resolve_default_db_path(db_arg)
            if not db_path.exists():
                print("[]")
                return 0
            store = DuelStore(db_path=db_path, readonly=True)
            print(json.dumps(store.list_rooms(limit=args.limit, status_filter=args.status), ensure_ascii=False, indent=2))
            return 0

        if cmd == "delete":
            db_path = resolve_default_db_path(db_arg)
            if not db_path.exists():
                print(f"Error: database not found at {db_path}.", file=sys.stderr)
                return 1
            store = DuelStore(db_path=db_path)
            print(json.dumps(store.delete_room(args.room_id, delete_transcript=args.delete_transcript), ensure_ascii=False, indent=2))
            return 0

        if cmd == "prune":
            db_path = resolve_default_db_path(db_arg)
            if not db_path.exists():
                print(json.dumps({"deleted_rooms": [], "deleted_count": 0, "transcripts_deleted": 0, "vacuumed": False}, ensure_ascii=False, indent=2))
                return 0
            store = DuelStore(db_path=db_path)
            print(
                json.dumps(
                    store.prune_rooms(
                        older_than_days=args.older_than,
                        include_active=args.include_active,
                        delete_transcripts=args.delete_transcripts,
                        vacuum=args.vacuum,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        if cmd == "transcript":
            db_path = resolve_default_db_path(db_arg)
            if not db_path.exists():
                print(f"Error: database not found at {db_path}. No duels recorded yet.", file=sys.stderr)
                return 1
            store = DuelStore(db_path=db_path)
            path = store.export_transcript(args.room_id, locale=args.lang)
            print(f"Saved transcript: {path}")
            print()
            print(path.read_text(encoding="utf-8"))
            return 0

        if cmd == "watch":
            return run_watch_server(
                db_path=db_arg,
                room_id=args.room_id,
                port=args.port,
                locale=args.lang,
                open_browser=args.open,
            )

        parser.print_help()
        return 1
    except (ValueError, FileNotFoundError, OSError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
