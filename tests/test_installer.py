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
        self.assertEqual(project["version"], "1.4.1")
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
        self.assertEqual(json.loads(buf.getvalue())["version"], "1.4.1")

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

    def test_v14_vscode_zed_cline_roocode_adapters_and_uvx_detection(self) -> None:
        # VS Code uses "servers" with type="stdio"
        vs_res = install_client("vscode", home=self.fake_home)
        vs_data = json.loads(Path(vs_res["config_path"]).read_text(encoding="utf-8"))
        self.assertEqual(vs_data["servers"][SERVER_KEY]["type"], "stdio")
        uninstall_client("vscode", home=self.fake_home)
        vs_after = json.loads(Path(vs_res["config_path"]).read_text(encoding="utf-8"))
        self.assertNotIn(SERVER_KEY, vs_after["servers"])

        # Zed uses "context_servers" with command={path, args, env}
        zed_res = install_client("zed", home=self.fake_home)
        zed_data = json.loads(Path(zed_res["config_path"]).read_text(encoding="utf-8"))
        self.assertIn("path", zed_data["context_servers"][SERVER_KEY]["command"])
        # JSONC in Zed fails fast printing context_servers snippet
        Path(zed_res["config_path"]).write_text('{\n // comment\n "context_servers": {}\n}\n', encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            install_client("zed", home=self.fake_home)
        self.assertIn('"context_servers"', str(ctx.exception))

        # Cline & Roo Code write standard mcpServers
        cline_res = install_client("cline", home=self.fake_home)
        self.assertIn(SERVER_KEY, json.loads(Path(cline_res["config_path"]).read_text(encoding="utf-8"))["mcpServers"])
        roo_res = install_client("roo-code", home=self.fake_home)
        self.assertIn(SERVER_KEY, json.loads(Path(roo_res["config_path"]).read_text(encoding="utf-8"))["mcpServers"])

        # Windsurf detects modern devin config when legacy path is absent
        cfg_root = (
            self.fake_home / "Library" / "Application Support"
            if sys.platform == "darwin"
            else (self.fake_home / "AppData" / "Roaming" if os.name == "nt" else self.fake_home / ".config")
        )
        devin_cfg = cfg_root / "devin" / "mcp_config.json"
        devin_cfg.parent.mkdir(parents=True, exist_ok=True)
        devin_cfg.write_text('{"mcpServers": {}}', encoding="utf-8")
        statuses = {r["client"]: r for r in inspect_clients(home=self.fake_home)}
        self.assertEqual(Path(statuses["windsurf"]["config_path"]).resolve(), devin_cfg.resolve())

        # Ephemeral uvx environment resolves to ("uvx", ["chat-duel-mcp"])
        with mock.patch("chat_duel_mcp.installer.Path.exists", return_value=False), \
             mock.patch("chat_duel_mcp.installer.sys.executable", "/tmp/uv/cache/archive-v0/abc/bin/python"), \
             mock.patch("chat_duel_mcp.installer.shutil.which", return_value="/usr/bin/uvx"):
            cmd, args = resolve_server_command()
            self.assertEqual((cmd, args), ("uvx", ["chat-duel-mcp"]))

    def test_v14_cli_doctor_delete_and_prune(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["doctor", "--db", str(self.fake_home / "doc.db")])
        self.assertEqual(rc, 0)
        report = json.loads(buf.getvalue())
        self.assertTrue(report["ok"])
        names = {c["name"] for c in report["checks"]}
        self.assertEqual(names, {"python_version", "bundled_assets", "sqlite_wal", "client_configs", "stdio_smoke"})

        db_path = self.fake_home / "ops.db"
        store = DuelStore(db_path=db_path, transcripts_dir=self.fake_home / "tr")
        store.join_room("del-1", participant_id="a")
        store.conclude_room("del-1", "a", outcome="consensus", verdict="ok")
        out_del = io.StringIO()
        with redirect_stdout(out_del):
            self.assertEqual(cli_main(["delete", "del-1", "--db", str(db_path)]), 0)
        self.assertTrue(json.loads(out_del.getvalue())["deleted"])

        out_prune = io.StringIO()
        with redirect_stdout(out_prune):
            self.assertEqual(cli_main(["prune", "--older-than", "30", "--db", str(db_path)]), 0)
        self.assertEqual(json.loads(out_prune.getvalue())["deleted_count"], 0)

    def test_v141_doctor_wal_no_temp_fallback_when_no_ancestor(self) -> None:
        from chat_duel_mcp.doctor import _check_sqlite_wal

        with mock.patch("chat_duel_mcp.doctor._find_existing_ancestor", return_value=None):
            res = _check_sqlite_wal(self.fake_home / "nonexistent" / "duels.db")
        self.assertFalse(res["ok"])
        self.assertIn("no existing writable ancestor", res["detail"])

        # Non-existent subdir under an existing dir probes that ancestor (never system temp dir).
        sub_db = self.fake_home / "new-subdir" / "duels.db"
        res2 = _check_sqlite_wal(sub_db)
        self.assertTrue(res2["ok"])
        self.assertIn(f"probe_dir={self.fake_home}", res2["detail"])
        self.assertIn("target_dir_exists=False", res2["detail"])


if __name__ == "__main__":
    unittest.main()
