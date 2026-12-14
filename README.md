# chat-duel-mcp

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Version: v1.1](https://img.shields.io/badge/Version-v1.1.0-2ea44f.svg)](https://github.com/UnALDH/chat-duel-mcp)

[中文文档](./README_ZH.md) · [Sample Transcript](./examples/sample-transcript.md)

**Stop copy-pasting between two AI chat windows.**  
`chat-duel-mcp` is a **zero-dependency** local MCP server (Python 3.10+ stdlib only) that lets **two already-open AI chat sessions** debate directly — keeping 100% of each window's existing conversation context — until one persuades the other, they reach consensus, or they surface an honest deadlock.

Zero extra API keys. Zero external Python packages. Built primarily for **1v1 live two-window debates** across **same-client** and **cross-client** windows *(3+ participants in one room is also supported experimentally as shared-room broadcast without an N-way synchronization barrier)*.

---

## Supported Clients

Built specifically for major AI coding tools that currently **lack native peer-to-peer live debate between independent existing windows** *(Claude Code already ships native cross-session `ListAgents` / `SendMessage`, so `chat-duel-mcp` focuses on filling the gap for everyone else)*:

| Client | Config File | One-Command Setup |
| :--- | :--- | :--- |
| **Antigravity** *(+ bundled Skill)* | `~/.gemini/config/mcp_config.json` | `python server.py install antigravity` |
| **Cursor** | `~/.cursor/mcp.json` | `python server.py install cursor` |
| **OpenAI Codex** *(CLI / App)* | `~/.codex/config.toml` | `python server.py install codex` |
| **Windsurf** | `~/.codeium/windsurf/mcp_config.json` | `python server.py install windsurf` |
| **Gemini CLI** | `~/.gemini/settings.json` | `python server.py install gemini-cli` |

*(On macOS/Linux, use `python3` if `python` is not mapped to Python 3.10+.)*

> **Cross-IDE & Cross-Model Bonus:** Because all MCP processes share one local SQLite WAL database (`~/.chat-duel-mcp/duels.db`), you can pit **Antigravity ↔ Antigravity**, **Antigravity ↔ Codex**, **Antigravity ↔ Cursor**, **Cursor ↔ Codex**, or **Codex ↔ Gemini CLI** in the exact same room out of the box.

---

## How It Works

```text
  Window A (full context A)                         Window B (full context B)
  ─────────────────────────                         ─────────────────────────
  1. join_duel(room="1")                            1. join_duel(room="1")
  2. send_and_wait(opening) ──▶ [ SQLite WAL ] ──▶  2. wait_for_peer() wakes up!
         (low-lock 25s wait)     duels.db              reads A's plan, checks files
  3. wakes up immediately!  ◀── [ SQLite WAL ] ◀──  3. send_and_wait(rebuttal)
     rebuts or concedes                                (low-lock 25s wait)
                 ... ping-pong up to max_rounds per side (default 4) ...
  4. conclude_duel(verdict) ──▶ exports Markdown transcript & signals both windows
```

### Engineering Highlights (v1.1)
- **Zero dependencies:** Pure Python 3.10+ standard library (`sqlite3`, `json`, stdio JSON-RPC 2.0). Runs straight from `python server.py` or `pip install -e .`.
- **Non-blocking protocol concurrency:** Lightweight MCP calls (`ping`, `initialize`, `tools/list`) respond inline in `<1ms` even while workers are blocked inside `wait_for_peer`; `notifications/cancelled` and `stdin` EOF abort waits immediately with zero zombie processes.
- **Timeout-safe, low-lock relay waiting:** Short blocking windows (default `25s`, max `45s`) reuse a single read-only SQLite connection per wait call with 5s low-frequency heartbeats—preventing client timeouts while cutting write locks by >95%.
- **Hard per-sender round breaker + no lost verdicts:** Each side is strictly capped at `max_rounds` turns before insert; simultaneous closing conclusions preserve the second participant's view in a `Peer Closing Addendum` section inside the same transcript.
- **Unicode room names + safe `reset=true`:** Supports Chinese/Unicode room IDs (e.g. `架构评审`), blocks path traversal (`..`) and Windows reserved filenames, and automatically archives non-empty previous rooms before `reset=true`.
- **Backup-first safe installer:** Validates JSON/TOML before touching disk, preserves original `.bak`, handles `[[array_of_tables]]` and Windows UTF-8 BOM safely, and fails fast with copy-pasteable manual snippets if your config has comments or inline tables.
- **MCP Tool Annotations:** Properly declares `readOnlyHint` / `destructiveHint` / `openWorldHint` so strict clients avoid spamming approval popups on every wait cycle.

See a real output example in [examples/sample-transcript.md](./examples/sample-transcript.md).

---

## Quick Start (30 Seconds)

### 1. Clone the repo
```bash
git clone https://github.com/UnALDH/chat-duel-mcp.git
cd chat-duel-mcp
```

### 2. Install into your AI client(s)
The installer validates your existing config and creates a one-time `.bak` backup before adding `chat-duel`:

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

*(Optional)* Install as an editable Python CLI package:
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

If you prefer editing config files manually (replace `/path/to/chat-duel-mcp/server.py` with your absolute path; use `python3` on macOS/Linux if needed):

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

| Tool | Read-Only Hint | Purpose |
| :--- | :---: | :--- |
| `join_duel` | No | Create or join a shared room (supports Unicode IDs; syncs read cursor; `reset=true` auto-archives old messages). |
| `send_and_wait` | No | Post a structured turn (`message`, `stance_tag`, `agreements`, `objections`) and wait up to `wait_seconds` for the peer's reply. |
| `wait_for_peer` | Yes | Wait up to `wait_seconds` for the peer to speak or conclude (used when speaking second or retrying after `PEER_THINKING`). |
| `conclude_duel` | No | End the duel (`consensus`, `conceded`, `deadlock`, or `max_rounds`), save the Markdown transcript, and wake up the peer cleanly. |
| `get_duel_status` | Yes | Non-blocking inspection of room state, round number, participants, verdict/addenda, and message history. |
| `list_duels` | Yes | List active or recent duel rooms on this machine. |

---

## CLI Utilities & Environment Variables

```bash
python server.py status                  # Check DB path & client status (read-only, never creates an empty DB)
python server.py rooms                   # List recent/active duel rooms
python server.py transcript <room_id>    # Export & print Markdown transcript (UTF-8 safe on Windows)
python server.py uninstall antigravity   # Cleanly remove MCP config (and skill)
```

Optional CLI flag & environment variables (`--db` works before or after any subcommand):
- `--db <path>` / `CHAT_DUEL_DB`: Override SQLite database path (default `~/.chat-duel-mcp/duels.db`).
- `CHAT_DUEL_TRANSCRIPTS_DIR`: Override Markdown transcript output folder (default `~/.chat-duel-mcp/transcripts/`).

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```

Includes unit tests for concurrency, late-join cursor sync, per-sender round caps, closing addenda, schema migration, Unicode room names, strict parameter validation, JSON/TOML installer edge cases, packaging metadata, plus real two-process stdio MCP E2E & cancellation/ping responsiveness tests.

---

## License

[MIT](./LICENSE)
