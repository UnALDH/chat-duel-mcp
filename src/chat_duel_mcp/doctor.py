"""Self-diagnostics command (`chat-duel-mcp doctor`) for Python, assets, WAL, configs, and stdio smoke test."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .installer import extract_configured_command, get_client_specs, resolve_bundled_skill_path
from .store import resolve_default_db_path
from .tools import OVERVIEW_RESOURCE_URI, resolve_overview_html_path


def _check_python() -> dict[str, Any]:
    ok = sys.version_info >= (3, 10)
    return {
        "name": "python_version",
        "ok": ok,
        "detail": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro} ({sys.executable})",
    }


def _check_assets() -> dict[str, Any]:
    html_path = resolve_overview_html_path()
    skill_path = resolve_bundled_skill_path()
    html_ok = html_path.exists() and html_path.stat().st_size > 100
    skill_ok = skill_path is not None and skill_path.exists() and skill_path.stat().st_size > 100
    return {
        "name": "bundled_assets",
        "ok": html_ok and skill_ok,
        "detail": f"overview.html={'ok' if html_ok else 'missing'} ({html_path}); SKILL.md={'ok' if skill_ok else 'missing'}",
    }


def _find_existing_ancestor(path: Path) -> Path | None:
    cur = path
    while True:
        if cur.exists():
            return cur if cur.is_dir() else None
        parent = cur.parent
        if parent == cur:
            return None
        cur = parent


def _check_sqlite_wal(db_path: Path) -> dict[str, Any]:
    target_dir = db_path.parent
    probe_parent = _find_existing_ancestor(target_dir)
    if probe_parent is None:
        return {
            "name": "sqlite_wal",
            "ok": False,
            "detail": f"target_dir={target_dir} has no existing writable ancestor directory (unmounted drive or invalid path).",
        }
    try:
        with tempfile.TemporaryDirectory(dir=str(probe_parent)) as tmp:
            probe_db = Path(tmp) / "wal_probe.db"
            conn = sqlite3.connect(str(probe_db), timeout=5.0, isolation_level=None)
            try:
                mode = str(conn.execute("PRAGMA journal_mode = WAL;").fetchone()[0]).lower()
                conn.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY);")
                conn.execute("INSERT INTO probe (id) VALUES (1);")
                val = conn.execute("SELECT id FROM probe;").fetchone()[0]
            finally:
                conn.close()
            ok = mode == "wal" and val == 1
            return {
                "name": "sqlite_wal",
                "ok": ok,
                "detail": (
                    f"journal_mode={mode}, target_dir={target_dir}, "
                    f"probe_dir={probe_parent}, target_dir_exists={target_dir.exists()}"
                ),
            }
    except Exception as exc:
        return {
            "name": "sqlite_wal",
            "ok": False,
            "detail": f"{type(exc).__name__} in {probe_parent} (target_dir={target_dir}): {exc}",
        }


def _check_client_configs(home: Path | None = None) -> dict[str, Any]:
    issues: list[str] = []
    checked = 0
    for spec in get_client_specs(home).values():
        if not spec.config_path.exists():
            continue
        try:
            cmd_pair = extract_configured_command(spec)
        except Exception as exc:
            issues.append(f"{spec.id}: invalid config ({exc})")
            continue
        if cmd_pair is None:
            continue
        checked += 1
        cmd, args = cmd_pair
        cmd_exists = Path(cmd).exists() or shutil.which(cmd) is not None
        if not cmd_exists:
            issues.append(f"{spec.id}: command not found ({cmd})")
        if args and args[0].endswith(".py") and not Path(args[0]).exists():
            issues.append(f"{spec.id}: server script missing ({args[0]})")
    return {
        "name": "client_configs",
        "ok": len(issues) == 0,
        "detail": f"checked={checked}; " + ("; ".join(issues) if issues else "all configured commands valid"),
    }


def _check_stdio_smoke() -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[2]
    server_py = repo_root / "server.py"
    cmd = [sys.executable, str(server_py)] if server_py.exists() else [sys.executable, "-m", "chat_duel_mcp", "serve"]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
            env["CHAT_DUEL_DB"] = str(Path(tmp) / "smoke.db")
            env["CHAT_DUEL_TRANSCRIPTS_DIR"] = str(Path(tmp) / "tr")
            reqs = "\n".join(
                [
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {"protocolVersion": "2025-11-25", "clientInfo": {"name": "doctor"}},
                        }
                    ),
                    json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": OVERVIEW_RESOURCE_URI}}),
                ]
            ) + "\n"
            proc = subprocess.run(
                cmd,
                input=reqs,
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=10,
                env=env,
            )
            lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
            if proc.returncode != 0 or len(lines) < 2:
                return {
                    "name": "stdio_smoke",
                    "ok": False,
                    "detail": f"rc={proc.returncode}, responses={len(lines)}, stderr={proc.stderr.strip()[:200]}",
                }
            init_resp = json.loads(lines[0])
            res_resp = json.loads(lines[1])
            init_ok = "serverInfo" in init_resp.get("result", {})
            html_text = res_resp.get("result", {}).get("contents", [{}])[0].get("text", "")
            res_ok = "<!doctype html>" in html_text.lower()
            return {
                "name": "stdio_smoke",
                "ok": init_ok and res_ok,
                "detail": f"initialize={'ok' if init_ok else 'fail'}, resources/read={'ok' if res_ok else 'fail'} ({len(html_text)} chars)",
            }
    except Exception as exc:
        return {
            "name": "stdio_smoke",
            "ok": False,
            "detail": f"{type(exc).__name__}: {exc}",
        }


def run_doctor(db_path: Path | None = None, home: Path | None = None) -> dict[str, Any]:
    target_db = resolve_default_db_path(db_path)
    checks = [
        _check_python(),
        _check_assets(),
        _check_sqlite_wal(target_db),
        _check_client_configs(home=home),
        _check_stdio_smoke(),
    ]
    return {
        "ok": all(c["ok"] for c in checks),
        "db_path": str(target_db),
        "checks": checks,
    }
