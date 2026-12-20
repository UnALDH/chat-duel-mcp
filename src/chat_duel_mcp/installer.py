"""Safe, backup-first multi-client MCP configuration installer with schema adapters."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .locks import atomic_write_text

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

SERVER_KEY = "chat-duel"


@dataclass(frozen=True)
class ClientSpec:
    id: str
    display_name: str
    config_format: str  # "json" | "toml"
    config_path: Path
    skill_dir: Path | None = None
    json_root_key: str = "mcpServers"
    json_entry_style: str = "standard"  # "standard" | "vscode" | "zed"
    alt_detect_paths: tuple[Path, ...] = ()


def _platform_config_root(home: Path) -> Path:
    if sys.platform == "darwin":
        return home / "Library" / "Application Support"
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        return Path(appdata).expanduser().resolve() if appdata else (home / "AppData" / "Roaming")
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return Path(xdg).expanduser().resolve() if xdg else (home / ".config")


def _resolve_windsurf_path(home: Path, cfg_root: Path) -> Path:
    legacy = home / ".codeium" / "windsurf" / "mcp_config.json"
    modern_devin = cfg_root / "devin" / "mcp_config.json"
    if modern_devin.exists() and not legacy.exists():
        return modern_devin
    return legacy


def _resolve_cline_path(home: Path, cfg_root: Path) -> Path:
    standalone = home / ".cline" / "data" / "settings" / "cline_mcp_settings.json"
    vscode_global = (
        cfg_root / "Code" / "User" / "globalStorage" / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json"
    )
    if standalone.exists() or not vscode_global.exists():
        return standalone
    return vscode_global


def get_client_specs(home: Path | None = None) -> dict[str, ClientSpec]:
    base = (home or Path.home()).expanduser().resolve()
    cfg_root = _platform_config_root(base) if home is None else (
        base / "Library" / "Application Support"
        if sys.platform == "darwin"
        else (base / "AppData" / "Roaming" if os.name == "nt" else base / ".config")
    )
    vscode_user = cfg_root / "Code" / "User"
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
        "vscode": ClientSpec(
            id="vscode",
            display_name="VS Code (GitHub Copilot MCP)",
            config_format="json",
            config_path=vscode_user / "mcp.json",
            json_root_key="servers",
            json_entry_style="vscode",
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
            config_path=_resolve_windsurf_path(base, cfg_root),
            alt_detect_paths=(cfg_root / "devin" / "mcp_config.json", base / ".codeium" / "windsurf" / "mcp_config.json"),
        ),
        "gemini-cli": ClientSpec(
            id="gemini-cli",
            display_name="Gemini CLI",
            config_format="json",
            config_path=base / ".gemini" / "settings.json",
        ),
        "cline": ClientSpec(
            id="cline",
            display_name="Cline",
            config_format="json",
            config_path=_resolve_cline_path(base, cfg_root),
            alt_detect_paths=(
                base / ".cline" / "data" / "settings" / "cline_mcp_settings.json",
                vscode_user / "globalStorage" / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json",
            ),
        ),
        "roo-code": ClientSpec(
            id="roo-code",
            display_name="Roo Code",
            config_format="json",
            config_path=vscode_user / "globalStorage" / "rooveterinaryinc.roo-cline" / "settings" / "mcp_settings.json",
        ),
        "zed": ClientSpec(
            id="zed",
            display_name="Zed",
            config_format="json",
            config_path=cfg_root / "zed" / "settings.json",
            json_root_key="context_servers",
            json_entry_style="zed",
        ),
    }


def is_client_detected(spec: ClientSpec) -> bool:
    if spec.id == "gemini-cli":
        # Do not treat ~/.gemini directory alone as Gemini CLI (Antigravity also uses ~/.gemini).
        return spec.config_path.exists() or shutil.which("gemini") is not None
    if spec.config_path.exists() or spec.config_path.parent.exists():
        return True
    return any(p.exists() or p.parent.exists() for p in spec.alt_detect_paths)


def _is_ephemeral_uvx_python(executable: str) -> bool:
    norm = executable.replace("\\", "/").lower()
    return ("/uv/cache/" in norm and "/archive-v" in norm) or "/uvx/" in norm


def resolve_server_command(
    python_executable: str | None = None,
    server_script: Path | None = None,
) -> tuple[str, list[str]]:
    """Build a reliable command + args pair, detecting ephemeral uvx environments and preserving venv symlinks."""
    raw_py = python_executable or sys.executable
    py = os.path.abspath(os.path.expanduser(raw_py))
    if server_script is not None:
        script_path = Path(server_script).expanduser().resolve()
        if script_path.exists():
            return py, [str(script_path)]

    repo_root_server = Path(__file__).resolve().parents[2] / "server.py"
    if repo_root_server.exists():
        return py, [str(repo_root_server)]

    if python_executable is None and _is_ephemeral_uvx_python(py) and shutil.which("uvx") is not None:
        return "uvx", ["chat-duel-mcp"]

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
    """Create a one-time .bak backup preserving the user's original pre-install file."""
    if not path.exists():
        return None
    backup_path = path.with_name(path.name + ".bak")
    if not backup_path.exists():
        shutil.copy2(path, backup_path)
    return backup_path


def _atomic_write_text(path: Path, text: str) -> None:
    atomic_write_text(path, text)


def _build_json_entry(
    spec: ClientSpec,
    command: str,
    args: list[str],
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    if spec.json_entry_style == "vscode":
        entry: dict[str, Any] = {"type": "stdio", "command": command, "args": args}
        if extra_env:
            entry["env"] = dict(extra_env)
        return entry
    if spec.json_entry_style == "zed":
        cmd_obj: dict[str, Any] = {"path": command, "args": args}
        if extra_env:
            cmd_obj["env"] = dict(extra_env)
        return {"command": cmd_obj}
    entry = {"command": command, "args": args}
    if extra_env:
        entry["env"] = dict(extra_env)
    return entry


def _render_manual_json_snippet(
    spec: ClientSpec,
    command: str,
    args: list[str],
    extra_env: dict[str, str] | None = None,
) -> str:
    entry = _build_json_entry(spec, command, args, extra_env)
    return json.dumps({spec.json_root_key: {SERVER_KEY: entry}}, ensure_ascii=False, indent=2)


def _toml_basic_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _render_codex_toml_block(command: str, args: list[str], extra_env: dict[str, str] | None = None) -> str:
    args_toml = ", ".join(_toml_basic_string(a) for a in args)
    lines = [
        f'[mcp_servers."{SERVER_KEY}"]',
        f"command = {_toml_basic_string(command)}",
        f"args = [{args_toml}]",
    ]
    if extra_env:
        lines.append("")
        lines.append(f'[mcp_servers."{SERVER_KEY}".env]')
        for k, v in extra_env.items():
            lines.append(f"{k} = {_toml_basic_string(v)}")
    return "\n".join(lines) + "\n"


def _install_json_config(
    spec: ClientSpec,
    command: str,
    args: list[str],
    extra_env: dict[str, str] | None = None,
) -> Path | None:
    path = spec.config_path
    root_key = spec.json_root_key
    if path.exists():
        raw = path.read_text(encoding="utf-8-sig").strip()
        if raw:
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                snippet = _render_manual_json_snippet(spec, command, args, extra_env)
                raise ValueError(
                    f"Refusing to overwrite {path}: file is not strict JSON (e.g., contains JSONC comments or trailing commas: {exc}).\n"
                    f"Please add this entry manually so your comments/formatting are preserved:\n{snippet}"
                ) from exc
        else:
            data = {}
    else:
        data = {}

    if not isinstance(data, dict):
        raise ValueError(f"Expected top-level JSON object in {path}.")

    servers = data.get(root_key)
    if servers is None:
        servers = {}
        data[root_key] = servers
    elif not isinstance(servers, dict):
        raise ValueError(f"'{root_key}' in {path} is not a JSON object.")

    servers[SERVER_KEY] = _build_json_entry(spec, command, args, extra_env)
    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"

    path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(path)
    _atomic_write_text(path, rendered)
    return backup


def _uninstall_json_config(spec: ClientSpec) -> bool:
    path = spec.config_path
    if not path.exists():
        return False
    raw = path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return False
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Refusing to modify {path}: invalid JSON ({exc}). Remove '{SERVER_KEY}' manually.") from exc
    if not isinstance(data, dict):
        return False
    servers = data.get(spec.json_root_key)
    if not isinstance(servers, dict) or SERVER_KEY not in servers:
        return False

    del servers[SERVER_KEY]
    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _backup_if_exists(path)
    _atomic_write_text(path, rendered)
    return True


_TOML_SECTION_RE = re.compile(r"^\s*(\[\[?)\s*([^\[\]]+?)\s*(\]\]?)\s*(?:#.*)?$")
_TOML_INLINE_MCP_RE = re.compile(r"^\s*mcp_servers\s*=\s*\{")
_TOML_INLINE_KEY_RE = re.compile(r"""^\s*(?:"chat-duel"|'chat-duel'|chat-duel)\s*=""")


def _split_toml_header_parts(header: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in header.strip():
        if quote is not None:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
        elif ch in ('"', "'"):
            quote = ch
        elif ch == ".":
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf).strip())
    return parts


def _is_chat_duel_toml_header(open_brackets: str, header: str) -> bool:
    if open_brackets != "[":
        return False
    parts = _split_toml_header_parts(header)
    return len(parts) >= 2 and parts[0] == "mcp_servers" and parts[1] == SERVER_KEY


def _strip_chat_duel_toml_sections(content: str) -> tuple[str, bool]:
    lines = content.splitlines()
    out_lines: list[str] = []
    skipping = False
    removed = False

    for line in lines:
        match = _TOML_SECTION_RE.match(line)
        if match and len(match.group(1)) == len(match.group(3)):
            open_brackets, header = match.group(1), match.group(2)
            if _is_chat_duel_toml_header(open_brackets, header):
                skipping = True
                removed = True
                continue
            skipping = False
        if not skipping:
            out_lines.append(line)

    while out_lines and out_lines[-1].strip() == "":
        out_lines.pop()

    rebuilt = ("\n".join(out_lines) + "\n") if out_lines else ""
    return rebuilt, removed


def _has_inline_chat_duel_toml(cleaned: str) -> bool:
    if not cleaned.strip():
        return False
    if tomllib is not None:
        parsed = tomllib.loads(cleaned)
        mcp_servers = parsed.get("mcp_servers")
        return isinstance(mcp_servers, dict) and SERVER_KEY in mcp_servers

    in_mcp_table = False
    for line in cleaned.splitlines():
        match = _TOML_SECTION_RE.match(line)
        if match and len(match.group(1)) == len(match.group(3)):
            parts = _split_toml_header_parts(match.group(2))
            in_mcp_table = match.group(1) == "[" and parts == ["mcp_servers"]
            continue
        if _TOML_INLINE_MCP_RE.match(line):
            return True
        if in_mcp_table and _TOML_INLINE_KEY_RE.match(line):
            return True
    return False


def _install_toml_config(path: Path, command: str, args: list[str], extra_env: dict[str, str] | None = None) -> Path | None:
    block = _render_codex_toml_block(command, args, extra_env)
    existing = path.read_text(encoding="utf-8-sig") if path.exists() else ""

    if existing.strip() and tomllib is not None:
        try:
            tomllib.loads(existing)
        except Exception as exc:
            raise ValueError(
                f"Refusing to modify {path}: existing TOML has syntax errors ({exc}).\n"
                f"Please fix the file and add this block manually:\n\n{block}"
            ) from exc

    cleaned, _ = _strip_chat_duel_toml_sections(existing)
    if _has_inline_chat_duel_toml(cleaned):
        raise ValueError(
            f"Refusing to modify {path}: '{SERVER_KEY}' or 'mcp_servers' appears to use inline-table syntax.\n"
            f"Please update {path} manually with:\n\n{block}"
        )

    combined = (cleaned + "\n" + block) if cleaned else block

    if tomllib is not None:
        try:
            tomllib.loads(combined)
        except Exception as exc:
            raise ValueError(
                f"Generated TOML failed validation ({exc}); refusing to touch {path}.\n"
                f"Please add this block manually:\n\n{block}"
            ) from exc

    path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup_if_exists(path)
    _atomic_write_text(path, combined)
    return backup


def _uninstall_toml_config(path: Path) -> bool:
    if not path.exists():
        return False
    existing = path.read_text(encoding="utf-8-sig")
    if existing.strip() and tomllib is not None:
        try:
            tomllib.loads(existing)
        except Exception as exc:
            raise ValueError(f"Refusing to modify {path}: existing TOML is invalid ({exc}).") from exc

    cleaned, removed = _strip_chat_duel_toml_sections(existing)
    if not removed:
        return False

    if cleaned.strip() and tomllib is not None:
        try:
            tomllib.loads(cleaned)
        except Exception as exc:
            raise ValueError(f"Refusing to write invalid TOML after uninstall ({exc}).") from exc

    _backup_if_exists(path)
    _atomic_write_text(path, cleaned)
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
        backup = _install_json_config(spec, command, args, extra_env)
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
        removed = _uninstall_json_config(spec)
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


def extract_configured_command(spec: ClientSpec) -> tuple[str, list[str]] | None:
    """Read the configured (command, args) entry for SERVER_KEY, or return None if absent/invalid."""
    if not spec.config_path.exists():
        return None
    content = spec.config_path.read_text(encoding="utf-8-sig")
    if not content.strip():
        return None
    if spec.config_format == "json":
        data = json.loads(content)
        if not isinstance(data, dict):
            return None
        servers = data.get(spec.json_root_key)
        if not isinstance(servers, dict) or SERVER_KEY not in servers:
            return None
        entry = servers[SERVER_KEY]
        if not isinstance(entry, dict):
            return None
        if spec.json_entry_style == "zed":
            cmd_obj = entry.get("command")
            if isinstance(cmd_obj, dict) and isinstance(cmd_obj.get("path"), str):
                args = cmd_obj.get("args")
                return cmd_obj["path"], [str(a) for a in args] if isinstance(args, list) else []
            return None
        if isinstance(entry.get("command"), str):
            args = entry.get("args")
            return entry["command"], [str(a) for a in args] if isinstance(args, list) else []
        return None

    if tomllib is not None:
        parsed = tomllib.loads(content)
        mcp_servers = parsed.get("mcp_servers")
        if isinstance(mcp_servers, dict) and isinstance(mcp_servers.get(SERVER_KEY), dict):
            entry = mcp_servers[SERVER_KEY]
            if isinstance(entry.get("command"), str):
                args = entry.get("args")
                return entry["command"], [str(a) for a in args] if isinstance(args, list) else []
    return None


def inspect_clients(home: Path | None = None) -> list[dict[str, Any]]:
    specs = get_client_specs(home)
    rows: list[dict[str, Any]] = []
    for spec in specs.values():
        exists = spec.config_path.exists()
        configured = False
        if exists:
            try:
                content = spec.config_path.read_text(encoding="utf-8-sig")
                if spec.config_format == "json":
                    data = json.loads(content) if content.strip() else {}
                    servers = data.get(spec.json_root_key) if isinstance(data, dict) else None
                    configured = isinstance(servers, dict) and SERVER_KEY in servers
                elif tomllib is not None:
                    parsed = tomllib.loads(content) if content.strip() else {}
                    mcp_servers = parsed.get("mcp_servers")
                    configured = isinstance(mcp_servers, dict) and SERVER_KEY in mcp_servers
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
                "detected": is_client_detected(spec),
                "configured": configured,
                "skill_installed": skill_installed if spec.skill_dir is not None else None,
            }
        )
    return rows
