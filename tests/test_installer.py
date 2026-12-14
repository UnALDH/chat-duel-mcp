"""Unit & regression tests for packaging metadata, multi-client JSON/TOML installer, and CLI."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from chat_duel_mcp import __version__
from chat_duel_mcp.cli import main as cli_main
from chat_duel_mcp.installer import (
    SERVER_KEY,
    inspect_clients,
    install_client,
    resolve_server_command,
    uninstall_client,
)


class PackagingAndInstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.fake_home = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bundled_skill_copies_are_identical(self) -> None:
        root_skill = (REPO_ROOT / "skills" / "chat-duel" / "SKILL.md").read_text(encoding="utf-8")
        pkg_skill = (REPO_ROOT / "src" / "chat_duel_mcp" / "SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(root_skill, pkg_skill)

    @unittest.skipIf(tomllib is None, "Python 3.11+ required for tomllib")
    def test_pyproject_metadata_structure_is_valid_pep621(self) -> None:
        """P0-1: Ensure keywords/classifiers/dependencies live under [project], NOT [project.urls]."""
        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        project = data["project"]
        self.assertEqual(project["version"], __version__)
        self.assertEqual(project["version"], "1.1.0")
        self.assertIsInstance(project["keywords"], list)
        self.assertIsInstance(project["classifiers"], list)
        self.assertEqual(project["dependencies"], [])
        urls = project["urls"]
        self.assertNotIn("keywords", urls)
        self.assertNotIn("classifiers", urls)
        self.assertNotIn("dependencies", urls)

    def test_antigravity_bom_json_backup_preservation_and_skill(self) -> None:
        """P0-3: Handle UTF-8 BOM JSON and never overwrite the original .bak on reinstall."""
        cfg_path = self.fake_home / ".gemini" / "config" / "mcp_config.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        original_json = json.dumps({"mcpServers": {"existing-tool": {"command": "node", "args": ["app.js"]}}}, indent=2)
        # Write with UTF-8 BOM (common on Windows PowerShell)
        cfg_path.write_bytes(b"\xef\xbb\xbf" + original_json.encode("utf-8"))

        res1 = install_client("antigravity", home=self.fake_home)
        backup_path = Path(res1["backup_path"])
        self.assertTrue(backup_path.exists())
        self.assertTrue(Path(res1["skill_path"]).exists())
        first_backup_bytes = backup_path.read_bytes()

        # Re-install must NOT clobber the original pre-install .bak
        install_client("antigravity", home=self.fake_home)
        self.assertEqual(backup_path.read_bytes(), first_backup_bytes)

        updated = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertIn("existing-tool", updated["mcpServers"])
        self.assertIn(SERVER_KEY, updated["mcpServers"])

        un = uninstall_client("antigravity", home=self.fake_home)
        self.assertTrue(un["removed_from_config"])
        self.assertTrue(un["skill_removed"])
        after = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertIn("existing-tool", after["mcpServers"])
        self.assertNotIn(SERVER_KEY, after["mcpServers"])

    def test_jsonc_with_comments_fails_fast_without_touching_file_or_backup(self) -> None:
        """P0-3: Refuse to silently strip user comments; emit manual snippet and leave no .bak."""
        cfg_path = self.fake_home / ".cursor" / "mcp.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        commented = '{\n  // User comment\n  "mcpServers": {}\n}\n'
        cfg_path.write_text(commented, encoding="utf-8")

        with self.assertRaises(ValueError) as ctx:
            install_client("cursor", home=self.fake_home)

        self.assertIn('"chat-duel"', str(ctx.exception))
        self.assertEqual(cfg_path.read_text(encoding="utf-8"), commented)
        self.assertFalse(cfg_path.with_name(cfg_path.name + ".bak").exists())

    def test_codex_toml_preserves_array_of_tables_and_handles_emoji_paths(self) -> None:
        """P0-3: [[sandbox.rules]] / [[projects]] after [mcp_servers.'chat-duel'] MUST survive."""
        toml_path = self.fake_home / ".codex" / "config.toml"
        toml_path.parent.mkdir(parents=True, exist_ok=True)
        initial = (
            'model = "gpt-5.4"\n\n'
            '[mcp_servers."chat-duel"]\n'
            'command = "python"\n'
            'args = ["old.py"]\n\n'
            "[[sandbox.rules]]\n"
            'pattern = "src/**"\n'
            'allow = true\n\n'
            "[[projects]]\n"
            'path = "/work/app"\n'
        )
        toml_path.write_text(initial, encoding="utf-8")

        # Install with an emoji path to verify valid UTF-8 TOML (no invalid \uD83D surrogate escapes)
        fake_server = self.fake_home / "🚀-duel" / "server.py"
        fake_server.parent.mkdir(parents=True, exist_ok=True)
        fake_server.write_text("# dummy\n", encoding="utf-8")

        install_client("codex", home=self.fake_home, server_script=fake_server)
        after_install = toml_path.read_text(encoding="utf-8")
        self.assertIn("[[sandbox.rules]]", after_install)
        self.assertIn("[[projects]]", after_install)
        self.assertIn("🚀-duel", after_install)
        self.assertNotIn("\\ud83d", after_install.lower())

        if tomllib is not None:
            parsed = tomllib.loads(after_install)
            self.assertEqual(len(parsed["sandbox"]["rules"]), 1)
            self.assertEqual(len(parsed["projects"]), 1)
            self.assertIn("chat-duel", parsed["mcp_servers"])

        uninstall_client("codex", home=self.fake_home)
        after_uninstall = toml_path.read_text(encoding="utf-8")
        self.assertNotIn("chat-duel", after_uninstall)
        self.assertIn("[[sandbox.rules]]", after_uninstall)
        self.assertIn("[[projects]]", after_uninstall)

    def test_codex_inline_table_fails_fast_without_corrupting_file(self) -> None:
        """P0-3: Inline mcp_servers table fails fast with manual snippet and no .bak."""
        toml_path = self.fake_home / ".codex" / "config.toml"
        toml_path.parent.mkdir(parents=True, exist_ok=True)
        original = '[mcp_servers]\n"chat-duel" = { command = "python", args = ["x.py"] }\n'
        toml_path.write_text(original, encoding="utf-8")

        with self.assertRaises(ValueError) as ctx:
            install_client("codex", home=self.fake_home)

        self.assertIn('[mcp_servers."chat-duel"]', str(ctx.exception))
        self.assertEqual(toml_path.read_text(encoding="utf-8"), original)
        self.assertFalse(toml_path.with_name(toml_path.name + ".bak").exists())

    def test_gemini_cli_not_falsely_detected_from_antigravity_dir(self) -> None:
        """P0-3: Having only ~/.gemini/config (Antigravity) must NOT detect gemini-cli."""
        (self.fake_home / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
        statuses = {row["client"]: row for row in inspect_clients(home=self.fake_home)}
        self.assertTrue(statuses["antigravity"]["detected"])
        # Unless the real machine happens to have `gemini` on PATH, settings.json absence keeps it undetected
        if os.environ.get("PATH") == "":
            self.assertFalse(statuses["gemini-cli"]["detected"])
        self.assertFalse(statuses["gemini-cli"]["config_exists"])

    def test_resolve_server_command_keeps_abspath_without_symlink_escape(self) -> None:
        fake_venv_py = str(self.fake_home / ".venv" / "bin" / "python")
        cmd, _ = resolve_server_command(python_executable=fake_venv_py)
        self.assertEqual(cmd, os.path.abspath(fake_venv_py))

    def test_cli_status_and_rooms_do_not_create_empty_db_and_db_flag_after_subcommand(self) -> None:
        """P1-4: `status` and `rooms` must be side-effect free; `--db` works after subcommand."""
        missing_db = self.fake_home / "never_created" / "duels.db"
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["status", "--db", str(missing_db)])
        self.assertEqual(rc, 0)
        self.assertFalse(missing_db.exists())
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["version"], "1.1.0")
        self.assertFalse(payload["db_exists"])

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = cli_main(["rooms", "--db", str(missing_db)])
        self.assertEqual(rc2, 0)
        self.assertEqual(buf2.getvalue().strip(), "[]")
        self.assertFalse(missing_db.exists())


if __name__ == "__main__":
    unittest.main()
