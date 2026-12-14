"""Safe, backup-first MCP configuration installer for Antigravity, Cursor, Codex, Windsurf, and Gemini CLI."""

from __future__ import annotations

import json
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SERVER_KEY = "chat-duel"


@dataclass(frozen=True)
class ClientSpec:
    id: str
    display_name: str
    config_format: str  # "json" | "toml"
    config_path: Path
    skill_dir: Path | None = None


def get_client_specs(home: Path | None = None) -> dict[str, ClientSpec]:
    base = (home or Path.home()).expanduser().resolve()
    return {
        "antigravity": ClientSpec(
            id="antigravity",
            display_name="Antigravity",
            config_format="json",
            config_path=base / ".gemini" / "config" / "mcp_config.json",
            skill_dir=base / ".gemini" / "config" / "skills" / "chat-duel",
        ),
        "cursor": ClientSpec(
            id="cursor",
            display_name="Cursor",
            config_format="json",
            config_path=base / ".cursor" / "mcp.json",
        ),
        "codex": ClientSpec(
            id="codex",
            display_name="OpenAI Codex (CLI / App)",
            config_format="toml",
            config_path=base / ".codex" / "config.toml",
        ),
        "windsurf": ClientSpec(
            id="windsurf",
            display_name="Windsurf",
            config_format="json",
            config_path=base / ".codeium" / "windsurf" / "mcp_config.json",
        ),
        "gemini-cli": ClientSpec(
            id="gemini-cli",
            display_name="Gemini CLI",
            config_format="json",
            config_path=base / ".gemini" / "settings.json",
        ),
    }


def resolve_server_command(
    python_executable: str | None = None,
    server_script: Path | None = None,
) -> tuple[str, list[str]]:
    """Build a reliable command + args pair that works with zero third-party installs."""
    py = str(Path(python_executable or sys.executable).resolve())
    if server_script is not None:
        script_path = Path(server_script).resolve()
        if script_path.exists():
            return py, [str(script_path)]

    # Check if running from a source checkout containing server.py at repo root.
    repo_root_server = Path(__file__).resolve().parents[2] / "server.py"
    if repo_root_server.exists():
        return py, [str(repo_root_server)]

    # Fallback when installed as a wheel/package via pip or uvx.
    return py, ["-m", "chat_duel_mcp", "serve"]


def resolve_bundled_skill_path() -> Path | None:
    candidates = [
        Path(__file__).resolve().parents[2] / "skills" / "chat-duel" / "SKILL.md",
        Path(__file__).resolve().parent / "SKILL.md",
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


def _backup_if_exists(path: Path) -> Path | None:
    if not path.exists():
        return None
    backup_path = path.with_name(path.name + ".bak")
    shutil.copy2(path, backup_path)
    return backup_path


def _install_json_config(path: Path, command: str, args: list[str], extra_env: dict[str, str] | None = None) -> Path | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(path)

    if path.exists():
        raw = path.read_text(encoding="utf-8").strip()
        data = json.loads(raw) if raw else {}
    else:
        data = {}

    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")

    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError(f"'mcpServers' in {path} is not a JSON object.")

    entry: dict[str, Any] = {
        "command": command,
        "args": args,
    }
    if extra_env:
        entry["env"] = dict(extra_env)

    servers[SERVER_KEY] = entry
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return backup


def _uninstall_json_config(path: Path) -> bool:
    if not path.exists():
        return False
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return False
    data = json.loads(raw)
    if not isinstance(data, dict):
        return False
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or SERVER_KEY not in servers:
        return False

    _backup_if_exists(path)
    del servers[SERVER_KEY]
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return True


_TOML_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")


def _is_chat_duel_toml_header(header: str) -> bool:
    cleaned = header.strip().replace('"', "").replace("'", "")
    return cleaned == f"mcp_servers.{SERVER_KEY}" or cleaned.startswith(f"mcp_servers.{SERVER_KEY}.")


def _strip_chat_duel_toml_sections(content: str) -> tuple[str, bool]:
    lines = content.splitlines()
    out_lines: list[str] = []
    skipping = False
    removed = False

    for line in lines:
        match = _TOML_SECTION_RE.match(line)
        if match:
            if _is_chat_duel_toml_header(match.group(1)):
                skipping = True
                removed = True
                continue
            skipping = False
        if not skipping:
            out_lines.append(line)

    # Collapse trailing blank lines cleanly.
    while out_lines and out_lines[-1].strip() == "":
        out_lines.pop()

    rebuilt = ("\n".join(out_lines) + "\n") if out_lines else ""
    return rebuilt, removed


def _render_codex_toml_block(command: str, args: list[str], extra_env: dict[str, str] | None = None) -> str:
    args_toml = ", ".join(json.dumps(a) for a in args)
    lines = [
        f'[mcp_servers."{SERVER_KEY}"]',
        f"command = {json.dumps(command)}",
        f"args = [{args_toml}]",
    ]
    if extra_env:
        lines.append("")
        lines.append(f'[mcp_servers."{SERVER_KEY}".env]')
        for k, v in extra_env.items():
            lines.append(f"{k} = {json.dumps(v)}")
    return "\n".join(lines) + "\n"


def _install_toml_config(path: Path, command: str, args: list[str], extra_env: dict[str, str] | None = None) -> Path | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(path)

    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    cleaned, _ = _strip_chat_duel_toml_sections(existing)
    block = _render_codex_toml_block(command, args, extra_env)
    combined = (cleaned + "\n" + block) if cleaned else block
    path.write_text(combined, encoding="utf-8")
    return backup


def _uninstall_toml_config(path: Path) -> bool:
    if not path.exists():
        return False
    existing = path.read_text(encoding="utf-8")
    cleaned, removed = _strip_chat_duel_toml_sections(existing)
    if not removed:
        return False
    _backup_if_exists(path)
    path.write_text(cleaned, encoding="utf-8")
    return True


def install_client(
    client_id: str,
    home: Path | None = None,
    python_executable: str | None = None,
    server_script: Path | None = None,
    install_skill: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    specs = get_client_specs(home)
    if client_id not in specs:
        raise ValueError(f"Unsupported client '{client_id}'. Supported: {', '.join(specs)}")

    spec = specs[client_id]
    command, args = resolve_server_command(python_executable=python_executable, server_script=server_script)
    extra_env = {"PYTHONUTF8": "1"}
    if db_path is not None:
        extra_env["CHAT_DUEL_DB"] = str(Path(db_path).expanduser().resolve())

    if spec.config_format == "json":
        backup = _install_json_config(spec.config_path, command, args, extra_env)
    else:
        backup = _install_toml_config(spec.config_path, command, args, extra_env)

    installed_skill: str | None = None
    if install_skill and spec.skill_dir is not None:
        bundled = resolve_bundled_skill_path()
        if bundled is not None:
            spec.skill_dir.mkdir(parents=True, exist_ok=True)
            dest = spec.skill_dir / "SKILL.md"
            shutil.copy2(bundled, dest)
            installed_skill = str(dest)

    return {
        "client": spec.id,
        "display_name": spec.display_name,
        "config_path": str(spec.config_path),
        "backup_path": str(backup) if backup else None,
        "command": command,
        "args": args,
        "skill_path": installed_skill,
    }


def uninstall_client(client_id: str, home: Path | None = None, remove_skill: bool = True) -> dict[str, Any]:
    specs = get_client_specs(home)
    if client_id not in specs:
        raise ValueError(f"Unsupported client '{client_id}'. Supported: {', '.join(specs)}")

    spec = specs[client_id]
    if spec.config_format == "json":
        removed = _uninstall_json_config(spec.config_path)
    else:
        removed = _uninstall_toml_config(spec.config_path)

    skill_removed = False
    if remove_skill and spec.skill_dir is not None and spec.skill_dir.exists():
        shutil.rmtree(spec.skill_dir)
        skill_removed = True

    return {
        "client": spec.id,
        "config_path": str(spec.config_path),
        "removed_from_config": removed,
        "skill_removed": skill_removed,
    }


def inspect_clients(home: Path | None = None) -> list[dict[str, Any]]:
    specs = get_client_specs(home)
    rows: list[dict[str, Any]] = []
    for spec in specs.values():
        exists = spec.config_path.exists()
        configured = False
        if exists:
            try:
                content = spec.config_path.read_text(encoding="utf-8")
                if spec.config_format == "json":
                    data = json.loads(content) if content.strip() else {}
                    configured = isinstance(data, dict) and SERVER_KEY in (data.get("mcpServers") or {})
                else:
                    _, has_block = _strip_chat_duel_toml_sections(content)
                    configured = has_block
            except Exception:
                configured = False

        skill_installed = bool(spec.skill_dir and (spec.skill_dir / "SKILL.md").exists())
        rows.append(
            {
                "client": spec.id,
                "display_name": spec.display_name,
                "config_path": str(spec.config_path),
                "config_exists": exists,
                "configured": configured,
                "skill_installed": skill_installed if spec.skill_dir is not None else None,
            }
        )
    return rows
