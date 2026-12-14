"""Unit tests for multi-client JSON/TOML installer, backups, idempotency, and bundled skill sync."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from chat_duel_mcp.installer import (
    SERVER_KEY,
    inspect_clients,
    install_client,
    uninstall_client,
)


class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.fake_home = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bundled_skill_copies_are_identical(self) -> None:
        root_skill = (REPO_ROOT / "skills" / "chat-duel" / "SKILL.md").read_text(encoding="utf-8")
        pkg_skill = (REPO_ROOT / "src" / "chat_duel_mcp" / "SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(root_skill, pkg_skill)

    def test_antigravity_preserves_existing_servers_creates_backup_and_installs_skill(self) -> None:
        cfg_path = self.fake_home / ".gemini" / "config" / "mcp_config.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            json.dumps({"mcpServers": {"existing-tool": {"command": "node", "args": ["app.js"]}}}, indent=2),
            encoding="utf-8",
        )

        res = install_client("antigravity", home=self.fake_home)
        self.assertTrue(Path(res["backup_path"]).exists())
        self.assertTrue(Path(res["skill_path"]).exists())

        updated = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertIn("existing-tool", updated["mcpServers"])
        self.assertIn(SERVER_KEY, updated["mcpServers"])
        self.assertEqual(updated["mcpServers"][SERVER_KEY]["env"]["PYTHONUTF8"], "1")

        # Uninstall cleanly restores removal while keeping other servers.
        un = uninstall_client("antigravity", home=self.fake_home)
        self.assertTrue(un["removed_from_config"])
        self.assertTrue(un["skill_removed"])
        after = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertIn("existing-tool", after["mcpServers"])
        self.assertNotIn(SERVER_KEY, after["mcpServers"])

    def test_codex_toml_install_idempotent_and_preserves_other_sections(self) -> None:
        toml_path = self.fake_home / ".codex" / "config.toml"
        toml_path.parent.mkdir(parents=True, exist_ok=True)
        toml_path.write_text(
            'model = "gpt-5.4"\n\n[mcp_servers.other]\ncommand = "npx"\nargs = ["-y", "other"]\n',
            encoding="utf-8",
        )

        install_client("codex", home=self.fake_home)
        first_text = toml_path.read_text(encoding="utf-8")
        self.assertIn('[mcp_servers.other]', first_text)
        self.assertIn('[mcp_servers."chat-duel"]', first_text)
        self.assertIn('[mcp_servers."chat-duel".env]', first_text)

        # Re-installing must NOT duplicate the section.
        install_client("codex", home=self.fake_home)
        second_text = toml_path.read_text(encoding="utf-8")
        self.assertEqual(second_text.count('[mcp_servers."chat-duel"]'), 1)
        self.assertIn('model = "gpt-5.4"', second_text)

        # Verify TOML parses cleanly on Python 3.11+ tomllib.
        import tomllib

        parsed = tomllib.loads(second_text)
        self.assertIn("other", parsed["mcp_servers"])
        self.assertIn("chat-duel", parsed["mcp_servers"])

        # Uninstall cleanly removes only chat-duel sections.
        uninstall_client("codex", home=self.fake_home)
        after_text = toml_path.read_text(encoding="utf-8")
        self.assertNotIn("chat-duel", after_text)
        self.assertIn("[mcp_servers.other]", after_text)

    def test_all_five_clients_install_and_inspect(self) -> None:
        for cid in ("antigravity", "cursor", "codex", "windsurf", "gemini-cli"):
            install_client(cid, home=self.fake_home)

        statuses = {row["client"]: row for row in inspect_clients(home=self.fake_home)}
        self.assertEqual(set(statuses.keys()), {"antigravity", "cursor", "codex", "windsurf", "gemini-cli"})
        for cid, row in statuses.items():
            self.assertTrue(row["configured"], f"{cid} should be marked configured")


if __name__ == "__main__":
    unittest.main()
