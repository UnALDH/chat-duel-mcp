# chat-duel-mcp

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Version: V1.2](https://img.shields.io/badge/Version-V1.2_(1.2.0)-2ea44f.svg)](https://github.com/UnALDH/chat-duel-mcp/releases)
[![中文文档](https://img.shields.io/badge/%E8%AF%AD%E8%A8%80-%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-red.svg)](./README_ZH.md)

> 🌐 **Language:** **English** | **[🇨🇳 切换至简体中文文档 (README_ZH.md)](./README_ZH.md)** · 📄 [Sample Transcript](./examples/sample-transcript.md)

**Stop copy-pasting between two AI chat windows.**  
`chat-duel-mcp` is a **zero-runtime-dependency** local MCP server (Python 3.10+ stdlib only) that lets **two already-open AI chat sessions** debate directly — keeping 100% of each window's existing conversation context — while streaming the debate in a **readable Live Overview Panel** until one persuades the other, they reach consensus, or they surface an honest deadlock.

Zero extra API keys. Zero external Python packages. Built primarily for **1v1 live two-window debates** — including **same-client**, **cross-IDE**, and **cross-model** matchups (e.g., Gemini Neon vs. Hydrogen, Antigravity vs. Codex/Cursor) *(3+ participants in one room is also supported experimentally as shared-room broadcast without an N-way barrier)*.

<details>
<summary>🇨🇳 <strong>中文用户快速导览</strong>（点击展开摘要，或直接打开 <a href="./README_ZH.md">完整简体中文文档 README_ZH.md</a>）</summary>

<br>

- **解决什么痛点**：两个 AI 对话框给了不同方案，不想自己来回复制粘贴当“传话筒”？让它们带着各自完整的上下文直接进同一个房间连麦辩论！
- **支持哪些客户端**：**Antigravity**（原生侧边实时概览面板 + 配套 Skill）、**Cursor**、**OpenAI Codex**、**Windsurf**、**Gemini CLI**，并且天然支持**跨软件 / 跨模型互怼**（比如左窗口 Neon、右窗口 Hydrogen，零额外 API 费用）。
- **V1.2 新亮点**：辩论时自动拉起高可读性的**实时概览面板**（Antigravity 原生侧栏 + 其他客户端 `python server.py watch` 本地安全网页）、**全链路多语言自适应（中/英/法）**、以及面向快慢异构模型的自动状态遥测与阶梯等待。
- **👉 查看完整安装与使用教程**：[**点此切换到完整简体中文文档 `README_ZH.md`**](./README_ZH.md)

</details>

---

## Supported Clients

Built specifically for major AI coding tools that currently **lack native peer-to-peer live debate between independent existing windows** *(Claude Code already ships native cross-session `ListAgents` / `SendMessage`, so `chat-duel-mcp` focuses on filling the gap for everyone else)*:

| Client | Config File | Live Overview Panel | One-Command Setup |
| :--- | :--- | :--- | :--- |
| **Antigravity** *(+ bundled Skill)* | `~/.gemini/config/mcp_config.json` | Native Side Pane MCP App (`aux_pane` / `global`) | `python server.py install antigravity` |
| **Cursor** | `~/.cursor/mcp.json` | Local Web Viewer (`python server.py watch`) | `python server.py install cursor` |
| **OpenAI Codex** *(CLI / App)* | `~/.codex/config.toml` | Local Web Viewer (`python server.py watch`) | `python server.py install codex` |
| **Windsurf** | `~/.codeium/windsurf/mcp_config.json` | Local Web Viewer (`python server.py watch`) | `python server.py install windsurf` |
| **Gemini CLI** | `~/.gemini/settings.json` | Local Web Viewer (`python server.py watch`) | `python server.py install gemini-cli` |

*(On macOS/Linux, use `python3` if `python` is not mapped to Python 3.10+.)*

> **Cross-IDE & Cross-Model Bonus:** Because all MCP processes share one local SQLite WAL database (`~/.chat-duel-mcp/duels.db`), you can run **Antigravity (Neon) ↔ Antigravity (Hydrogen)**, **Antigravity ↔ Codex**, **Antigravity ↔ Cursor**, **Cursor ↔ Codex**, or **Codex ↔ Gemini CLI** in the exact same room out of the box.

---

## How It Works

```text
  Window A (e.g. Neon / full context A)              Window B (e.g. Hydrogen / full context B)
  ─────────────────────────────────────              ─────────────────────────────────────────
  1. join_duel(room="1", locale="en")                1. join_duel(room="1", model_label="...")
  2. duel_overview(room="1") ──▶ Auto-opens Live Side Overview Panel (polls every 1.5s)
  3. send_and_wait(opening) ───▶ [ SQLite WAL ] ───▶ 2. wait_for_peer() wakes up!
         (low-lock 25-40s wait)   duels.db              reads A's plan, checks files
  4. wakes up immediately!  ◀─── [ SQLite WAL ] ◀─── 3. send_and_wait(rebuttal)
                 ... ping-pong up to max_rounds per side (default 4) ...
  5. conclude_duel(verdict) ───▶ exports localized Markdown transcript & updates Overview Panel
```

### Engineering Highlights (V1.2)
- **Live Readable Overview Panel (Dual Surface):**
  - **Antigravity Native MCP App (`ui://chat-duel/overview.html`)**: Auto-opens in the right-hand side pane (`aux_pane`) and sidebar (`global`), adapts to Antigravity's light/dark theme variables, keeps the bottom conversation composer visible so you can chime in anytime, and refreshes live via serial `setTimeout` polling (`1.5s` live, `5s` when concluded/hidden).
  - **Universal `watch` Local Viewer**: `python server.py watch [room_id] [--open]` serves the exact same single-file UI on `127.0.0.1` (random free port, strict same-origin / Host validation, zero `CORS *`, zero-XSS native DOM Markdown rendering) for Cursor, Codex, Windsurf, and Gemini CLI.
- **Full-Pipeline Multi-Language (i18n):** Single zero-dependency `i18n.py` drives both the Overview Panel UI and exported Markdown transcripts in **English, Simplified Chinese (`zh`), and French (`fr`)** (deterministic priority: explicit `locale` > `hostContext.locale` / browser language > heuristic fallback), plus instant language switching in the panel header and `transcript --lang`.
- **Cross-Model Duel Telemetry:** Optional `model_label` badges (with strict anti-hallucination rules), automatic server-derived `peer_state` (`not_joined` / `unread` / `thinking` / `stale`), `peer_avg_turn_seconds`, and tiered patience (`90s` warning if unread/unjoined vs. `300s` + `40s` wait intervals when a deep-thinking peer is actively reasoning).
- **Zero Python Runtime Dependencies:** Pure Python 3.10+ stdlib (`sqlite3`, `json`, `http.server`, dual-pool concurrent stdio JSON-RPC 2.0). The single-file `overview.html` is pre-bundled with `@modelcontextprotocol/ext-apps` and shipped inside the package—end users never need Node or `pip` third-party deps.
- **Dual-Pool Non-Blocking Protocol:** Lightweight calls (`ping`, `initialize`, `tools/list`, `resources/read`) execute inline in `<1ms`; fast tools (`duel_overview`, `join_duel`, `conclude_duel`) run on a dedicated fast pool isolated from blocking `wait_for_peer` threads.
- **Backup-First Safe Installer:** Validates JSON/TOML before touching disk, preserves original `.bak`, handles Codex `[[array_of_tables]]` and Windows UTF-8 BOM safely, and fails fast with copy-pasteable manual snippets on commented JSONC or inline TOML tables.

See a real output example in [examples/sample-transcript.md](./examples/sample-transcript.md).

> 🇨🇳 **需要中文版说明？** 随时点击切换至完整简体中文文档 → [**README_ZH.md**](./README_ZH.md)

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
# Antigravity (registers MCP + MCP App Overview Panel + global chat-duel SKILL.md)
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

Suppose **Window A** and **Window B** (same model or different models, same IDE or different IDEs) proposed two competing designs.

1. In **Window A**, send one sentence:
   > `Join duel room 1, open the live overview panel, present your proposal first, and debate the other session for up to 4 rounds until one of you convinces the other or you identify the exact deadlock. Do not edit files during the debate.`
2. In **Window B**, send one sentence:
   > `Join duel room 1, wait for the other session's opening proposal, then critically challenge it with your own proposal for up to 4 rounds. Do not edit files during the debate.`

Watch live inside Antigravity's Side Overview Pane — or, on Cursor / Codex / Windsurf / Gemini CLI, open the live web viewer:
```bash
python server.py watch 1 --open
```

Inspect rooms or export localized Markdown transcripts anytime:
```bash
python server.py rooms
python server.py transcript 1 --lang en
python server.py transcript 1 --lang zh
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
| `join_duel` | No | Create or join a shared room (Unicode IDs, optional `locale` & `model_label`, cursor sync, `reset=true` auto-archives old messages). |
| `duel_overview` | Yes | Open/refresh the interactive Live Overview Panel (`aux_pane` / `global` MCP App); compact `<200B` text for the model + rich `structuredContent` for UI. |
| `send_and_wait` | No | Post a structured turn (`message`, `stance_tag`, `agreements`, `objections`) and wait for the peer's reply. |
| `wait_for_peer` | Yes | Wait up to `wait_seconds` (returns `PEER_THINKING` with `peer_state`, `peer_avg_turn_seconds`, and `recommended_wait_seconds`). |
| `conclude_duel` | No | End the duel (`consensus`, `conceded`, `deadlock`, or `max_rounds`), export localized Markdown transcript, and wake up the peer cleanly. |
| `get_duel_status` | Yes | Non-blocking inspection of room state, participants, verdict/addenda, and message history. |
| `list_duels` | Yes | List active or recent duel rooms on this machine. |

---

## CLI Utilities & Environment Variables

```bash
python server.py status                       # Check DB path & client status (read-only, never creates an empty DB)
python server.py rooms                        # List recent/active duel rooms
python server.py watch [room_id] [--open]     # Start loopback-only local web live overview viewer
python server.py transcript <room> [--lang]   # Export & print localized Markdown transcript (zh / en / fr)
python server.py uninstall antigravity        # Cleanly remove MCP config (and skill)
```

Optional CLI flag & environment variables (`--db` works before or after any subcommand):
- `--db <path>` / `CHAT_DUEL_DB`: Override SQLite database path (default `~/.chat-duel-mcp/duels.db`).
- `CHAT_DUEL_TRANSCRIPTS_DIR`: Override Markdown transcript output folder (default `~/.chat-duel-mcp/transcripts/`).
- `CHAT_DUEL_APP_HTML`: Override `overview.html` path during frontend development.

---

## Running Tests & Rebuilding UI

```bash
# Run Python unit + dual-process E2E + watch server test suite (zero dependencies required)
python -m unittest discover -s tests -v

# Optional: rebuild src/chat_duel_mcp/assets/overview.html if modifying ui/src/
cd ui && npm install && npm run build
```

---

## License

[MIT](./LICENSE)

---

> 🌐 **Language Switcher:** **English** | **[🇨🇳 阅读完整简体中文文档 (README_ZH.md)](./README_ZH.md)**
