"""Unit & regression tests for packaging metadata, multi-client JSON/TOML installer, and CLI (V1.2)."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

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
from chat_duel_mcp.store import DuelStore


class PackagingAndInstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.fake_home = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bundled_skill_and_overview_html_exist(self) -> None:
        root_skill = (REPO_ROOT / "skills" / "chat-duel" / "SKILL.md").read_text(encoding="utf-8")
        pkg_skill = (REPO_ROOT / "src" / "chat_duel_mcp" / "SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(root_skill, pkg_skill)

        html_path = REPO_ROOT / "src" / "chat_duel_mcp" / "assets" / "overview.html"
        self.assertTrue(html_path.exists())
        html = html_path.read_text(encoding="utf-8")
        self.assertIn("<!doctype html>", html.lower())
        self.assertIn("color-scheme", html)

    @unittest.skipIf(tomllib is None, "Python 3.11+ required for tomllib")
    def test_pyproject_metadata_structure_is_valid_pep621(self) -> None:
        data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        project = data["project"]
        self.assertEqual(project["version"], __version__)
        self.assertEqual(project["version"], "1.3.0")
        self.assertIsInstance(project["keywords"], list)
        self.assertIsInstance(project["classifiers"], list)
        self.assertEqual(project["dependencies"], [])
        self.assertNotIn("keywords", project["urls"])
        pkg_data = data["tool"]["setuptools"]["package-data"]["chat_duel_mcp"]
        self.assertIn("SKILL.md", pkg_data)
        self.assertIn("assets/overview.html", pkg_data)

    def test_antigravity_bom_json_backup_preservation_and_skill(self) -> None:
        cfg_path = self.fake_home / ".gemini" / "config" / "mcp_config.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        original_json = json.dumps({"mcpServers": {"existing-tool": {"command": "node", "args": ["app.js"]}}}, indent=2)
        cfg_path.write_bytes(b"\xef\xbb\xbf" + original_json.encode("utf-8"))

        res1 = install_client("antigravity", home=self.fake_home)
        backup_path = Path(res1["backup_path"])
        self.assertTrue(backup_path.exists())
        self.assertTrue(Path(res1["skill_path"]).exists())
        first_backup_bytes = backup_path.read_bytes()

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
        toml_path = self.fake_home / ".codex" / "config.toml"
        toml_path.parent.mkdir(parents=True, exist_ok=True)
        initial = (
            'model = "gpt-5.4"\n\n'
            '[mcp_servers."chat-duel"]\n'
            'command = "python"\n'
            'args = ["old.py"]\n\n'
            "[[sandbox.rules]]\n"
            'pattern = "src/**"\n'
            "allow = true\n\n"
            "[[projects]]\n"
            'path = "/work/app"\n'
        )
        toml_path.write_text(initial, encoding="utf-8")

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

        uninstall_client("codex", home=self.fake_home)
        after_uninstall = toml_path.read_text(encoding="utf-8")
        self.assertNotIn("chat-duel", after_uninstall)
        self.assertIn("[[sandbox.rules]]", after_uninstall)
        self.assertIn("[[projects]]", after_uninstall)

    def test_codex_inline_table_fails_fast_without_corrupting_file(self) -> None:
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
        """V1.1 micro-fix #4: Deterministic mock ensures gemini-cli is NOT detected from ~/.gemini alone."""
        (self.fake_home / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
        with mock.patch("shutil.which", return_value=None):
            statuses = {row["client"]: row for row in inspect_clients(home=self.fake_home)}
        self.assertTrue(statuses["antigravity"]["detected"])
        self.assertFalse(statuses["gemini-cli"]["detected"])

    def test_resolve_server_command_keeps_abspath_without_symlink_escape(self) -> None:
        fake_venv_py = str(self.fake_home / ".venv" / "bin" / "python")
        cmd, _ = resolve_server_command(python_executable=fake_venv_py)
        self.assertEqual(cmd, os.path.abspath(fake_venv_py))

    def test_cli_status_rooms_and_localized_transcript_lang_flag(self) -> None:
        missing_db = self.fake_home / "never_created" / "duels.db"
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["status", "--db", str(missing_db)])
        self.assertEqual(rc, 0)
        self.assertFalse(missing_db.exists())
        self.assertEqual(json.loads(buf.getvalue())["version"], "1.3.0")

        # Create a room and test `transcript --lang fr`
        db_path = self.fake_home / "duels.db"
        store = DuelStore(db_path=db_path, transcripts_dir=self.fake_home / "tr")
        store.join_room("r1", participant_id="a", topic="Test 🚀")
        store.conclude_room("r1", "a", outcome="consensus", verdict="Done 🚀")

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = cli_main(["transcript", "r1", "--lang", "fr", "--db", str(db_path)])
        self.assertEqual(rc2, 0)
        out = buf2.getvalue()
        self.assertIn("Compte rendu Chat Duel", out)
        self.assertIn("🚀", out)


if __name__ == "__main__":
    unittest.main()
