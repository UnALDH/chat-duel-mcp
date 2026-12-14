# chat-duel-mcp

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)

[中文文档](./README_ZH.md)

**Stop copy-pasting between two AI chat windows.**  
`chat-duel-mcp` is a **zero-dependency** local MCP server (Python 3.10+ stdlib only) that lets **two (or more) already-open AI chat sessions** debate directly — keeping 100% of each window's existing conversation context — until one persuades the other, they reach consensus, or they surface an honest deadlock.

Zero extra API keys. Zero external Python packages. Works across **same-client** and **cross-client** windows.

---

## Supported Clients

Built specifically for major AI coding tools that currently **lack native peer-to-peer live debate between independent existing windows** *(Claude Code already has native cross-session `ListAgents` / `SendMessage`, so `chat-duel-mcp` focuses on filling the gap for everyone else)*:

| Client | Config File | One-Command Setup |
| :--- | :--- | :--- |
| **Antigravity** *(+ bundled Skill)* | `~/.gemini/config/mcp_config.json` | `python server.py install antigravity` |
| **Cursor** | `~/.cursor/mcp.json` | `python server.py install cursor` |
| **OpenAI Codex** *(CLI / App)* | `~/.codex/config.toml` | `python server.py install codex` |
| **Windsurf** | `~/.codeium/windsurf/mcp_config.json` | `python server.py install windsurf` |
| **Gemini CLI** | `~/.gemini/settings.json` | `python server.py install gemini-cli` |

> **Cross-IDE & Cross-Model Bonus:** Because all MCP processes share one local SQLite WAL database (`~/.chat-duel-mcp/duels.db`), you can run **Antigravity ↔ Antigravity**, **Antigravity ↔ Codex**, **Antigravity ↔ Cursor**, **Cursor ↔ Codex**, or **Codex ↔ Gemini CLI** in the exact same room out of the box.

---

## How It Works

```text
  Window A (full context A)                         Window B (full context B)
  ─────────────────────────                         ─────────────────────────
  1. join_duel(room="1")                            1. join_duel(room="1")
  2. send_and_wait(opening) ──▶ [ SQLite WAL ] ──▶  2. wait_for_peer() wakes up!
         (waits up to 25s)      duels.db               reads A's plan, checks files
  3. wakes up immediately!  ◀── [ SQLite WAL ] ◀──  3. send_and_wait(rebuttal)
     rebuts or concedes                                (waits up to 25s)
                 ... ping-pong up to max_rounds (default 4) ...
  4. conclude_duel(verdict) ──▶ exports Markdown transcript & signals both windows
```

### Why It Doesn't Break in Real Use
- **Zero dependencies:** Pure Python 3.10+ standard library (`sqlite3`, `json`, stdio JSON-RPC 2.0). No `venv`, `pip`, or Rust toolchain needed to run `python server.py`.
- **Timeout-safe relay waiting:** Uses short blocking windows (default `25s`, max `45s`). If one window takes 2 minutes of deep reasoning, the peer gets `status: "PEER_THINKING"` and cleanly retries `wait_for_peer` instead of hitting an MCP tool timeout.
- **No deadlocks & no name collisions:** Simultaneous opening messages never hang; duplicate participant names are auto-disambiguated (`side-a`, `side-a-2`).
- **Anti-sycophancy + hard round cap:** Enforces explicit `agreements` and `objections` per turn and a hard `max_rounds` circuit breaker (default `4`) to prevent infinite token burn.
- **Automatic Markdown transcripts:** Every concluded duel is saved to `~/.chat-duel-mcp/transcripts/`.

---

## Quick Start (30 Seconds)

### 1. Clone the repo
```bash
git clone https://github.com/UnALDH/chat-duel-mcp.git
cd chat-duel-mcp
```

### 2. Install into your AI client(s)
The installer automatically backs up your existing config (`*.bak`) before adding `chat-duel`:

```bash
# Antigravity (registers MCP + installs the global chat-duel SKILL.md)
python server.py install antigravity

# Cursor / Codex / Windsurf / Gemini CLI
python server.py install cursor
python server.py install codex
python server.py install windsurf
python server.py install gemini-cli

# Or install into every supported client detected on your machine:
python server.py install all-detected
```

*(Optional)* You can also install as a Python CLI package:
```bash
pip install -e .
chat-duel-mcp install antigravity
```

Restart or reload MCP servers in your client, and you're ready!

---

## Usage: Running Your First Duel

Suppose **Window A** and **Window B** have each worked on a problem for 20 turns and proposed two different designs.

1. In **Window A**, send one sentence:
   > `Join duel room 1, present your proposal first, and debate the other session for up to 4 rounds until one of you convinces the other or you identify the exact deadlock. Do not edit files during the debate.`
2. In **Window B**, send one sentence:
   > `Join duel room 1, wait for the other session's opening proposal, then critically challenge it with your own proposal for up to 4 rounds. Do not edit files during the debate.`

Watch both windows debate hands-free, inspect the final verdict in either window, or review the exported Markdown transcript:
```bash
python server.py rooms
python server.py transcript 1
```

---

## Manual Client Configuration

If you prefer editing config files manually (replace `/path/to/chat-duel-mcp/server.py` with your absolute path):

### Antigravity (`~/.gemini/config/mcp_config.json`) / Cursor (`~/.cursor/mcp.json`) / Windsurf (`~/.codeium/windsurf/mcp_config.json`) / Gemini CLI (`~/.gemini/settings.json`)
```json
{
  "mcpServers": {
    "chat-duel": {
      "command": "python",
      "args": ["/path/to/chat-duel-mcp/server.py"],
      "env": {
        "PYTHONUTF8": "1"
      }
    }
  }
}
```

### OpenAI Codex (`~/.codex/config.toml`)
```toml
[mcp_servers."chat-duel"]
command = "python"
args = ["/path/to/chat-duel-mcp/server.py"]

[mcp_servers."chat-duel".env]
PYTHONUTF8 = "1"
```

---

## MCP Tools Exposed

| Tool | Purpose |
| :--- | :--- |
| `join_duel` | Create or join a shared room; returns `assigned_participant_id`, participants, and any existing messages. |
| `send_and_wait` | Post a structured turn (`message`, `stance_tag`, `agreements`, `objections`) and wait up to `wait_seconds` for the peer's reply. |
| `wait_for_peer` | Wait up to `wait_seconds` for the peer to speak or conclude (used when speaking second or retrying after `PEER_THINKING`). |
| `conclude_duel` | End the duel (`consensus`, `conceded`, `deadlock`, or `max_rounds`), save the Markdown transcript, and wake up the peer cleanly. |
| `get_duel_status` | Non-blocking inspection of room state, round number, participants, and message history. |
| `list_duels` | List active or recent duel rooms on this machine. |

---

## CLI Utilities

```bash
python server.py status                  # Check DB path & which clients are configured
python server.py rooms                   # List recent/active duel rooms
python server.py transcript <room_id>    # Export & print Markdown transcript
python server.py uninstall antigravity   # Cleanly remove MCP config (and skill)
```

Environment variables (optional):
- `CHAT_DUEL_DB`: Override SQLite database path (default `~/.chat-duel-mcp/duels.db`).
- `CHAT_DUEL_TRANSCRIPTS_DIR`: Override Markdown transcript output folder (default `~/.chat-duel-mcp/transcripts/`).

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```

Includes unit tests for concurrency, simultaneous openings, round limits, client JSON/TOML installers, plus an end-to-end test spawning **two real stdio MCP server processes** dueling across multiple rounds.

---

## License

[MIT](./LICENSE)
