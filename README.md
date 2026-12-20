<a id="english"></a>

<div align="center">

# chat-duel-mcp

**Stop copy-pasting between two AI chat windows — let them debate live.**  
**别再在两个 AI 对话框之间当“人肉复制粘贴传话筒”了——让它们直接连麦辩论。**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Version: V1.4.1](https://img.shields.io/badge/Version-V1.4.1_(1.4.1)-2ea44f.svg)](https://github.com/UnALDH/chat-duel-mcp/releases)
[![PyPI](https://img.shields.io/pypi/v/chat-duel-mcp.svg)](https://pypi.org/project/chat-duel-mcp/)
[![简体中文](https://img.shields.io/badge/%E8%AF%AD%E8%A8%80-%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-red.svg)](#chinese)

**🌐 [English](#english)** &nbsp;|&nbsp; **🇨🇳 [简体中文](#chinese)** &nbsp;|&nbsp; **📄 [Sample Transcript](./examples/sample-transcript.md)** &nbsp;|&nbsp; **🧪 [Real Bugs Case Study](./examples/v14-real-bugs-caught.md)**

</div>

---

`chat-duel-mcp` is a **zero-runtime-dependency** local MCP server (Python 3.10+ stdlib only) that lets **two already-open AI chat sessions** debate directly — keeping 100% of each window's existing conversation context — while streaming the debate in a **readable Live Overview Panel** until one persuades the other, they reach consensus, or they surface an honest deadlock.

Zero extra API keys. Zero external Python packages. Built primarily for **1v1 live two-window debates** — including **same-client**, **cross-IDE**, and **cross-model** matchups (e.g., Gemini Neon vs. Hydrogen, Antigravity vs. Codex/Cursor/VS Code) *(3+ participants in one room is also supported experimentally as shared-room broadcast without an N-way barrier)*.

### Supported Clients

| Client | Config Key / Format | Live Overview Panel | One-Command Setup |
| :--- | :--- | :--- | :--- |
| **Antigravity** *(+ bundled Skill)* | `~/.gemini/config/mcp_config.json` (`mcpServers`) | Native Side Pane MCP App (`aux_pane` / `global`) | `python server.py install antigravity` |
| **Cursor** | `~/.cursor/mcp.json` (`mcpServers`) | MCP Apps (`v2.6+`, experimental inline) + `watch` viewer | `python server.py install cursor` |
| **VS Code (Copilot MCP)** | `Code/User/mcp.json` (`servers`, `type: stdio`) | MCP Apps (experimental inline) + `watch` viewer | `python server.py install vscode` |
| **OpenAI Codex** *(CLI / App)* | `~/.codex/config.toml` (TOML) | Local Web Viewer (`python server.py watch`) | `python server.py install codex` |
| **Windsurf** | `~/.codeium/windsurf/mcp_config.json` *(or `devin/mcp_config.json`)* | Local Web Viewer (`python server.py watch`) | `python server.py install windsurf` |
| **Gemini CLI** | `~/.gemini/settings.json` (`mcpServers`) | Local Web Viewer (`python server.py watch`) | `python server.py install gemini-cli` |
| **Cline** | `~/.cline/data/settings/cline_mcp_settings.json` *(or VS Code storage)* | Local Web Viewer (`python server.py watch`) | `python server.py install cline` |
| **Roo Code** | VS Code `globalStorage/rooveterinaryinc.roo-cline/.../mcp_settings.json` | Local Web Viewer (`python server.py watch`) | `python server.py install roo-code` |
| **Zed** | `zed/settings.json` (`context_servers`) | Local Web Viewer (`python server.py watch`) | `python server.py install zed` |

*(On macOS/Linux, use `python3` if `python` is not mapped to Python 3.10+. Note: Cursor v2.6+ and VS Code Copilot support MCP Apps inline widgets over `ui://`; our single-file UI adapts polling to `2.5s` on narrow ≤700px inline cards and always falls back to `watch`. If a client config contains JSONC comments, `install` refuses to overwrite it and prints a copy-pasteable manual snippet.)*

> **Cross-IDE & Cross-Model Bonus:** Because all MCP processes share one local SQLite WAL database (`~/.chat-duel-mcp/duels.db`), you can run **Antigravity ↔ Antigravity**, **Antigravity ↔ Codex**, **VS Code ↔ Cursor**, **Cursor ↔ Codex**, or **Codex ↔ Gemini CLI** in the exact same room out of the box.

### What's New in V1.4 (`1.4.0`)
- **Anti-Sycophancy Protocol Upgrade:**
  - **Objection Ledger (`O1`, `O2`, ...):** The server assigns monotonic short IDs to every new objection. Peers track them with `addressed_objections: [{id, status: "addressed"|"conceded"|"unresolved", note}]` (soft-guided in `next_action`, never rejecting minor formatting slips).
  - **Required Concession Rationale:** Using `stance_tag="concession"` now requires a non-empty `changed_mind_because` explaining the concrete counterexample or evidence.
  - **Optional Round 1 Blind Opening (`blind_opening: true`):** Seals both sides' Round 1 proposals (including inside `get_duel_status` and the Live Overview Panel) until both submit, unlocking simultaneously to reduce anchoring bias.
- **Consensus vs. Open Objections Summary Panel:** Collapsible pinned two-column overview right under the participant cards, showing agreed/resolved items alongside open objection IDs (`O1`, `O2`…). Localized **Copy Arbiter Prompt** now prioritizes **all** unresolved ledger objections and reads 100% from `i18n.py`.
- **Operations & Ecosystem:** New `doctor` (Python, assets, SQLite WAL probe, configured command checks, stdio smoke test), `delete`, and `prune` CLI commands; schema-adapted installers for **VS Code, Cline, Roo Code, and Zed** (plus modern Windsurf `devin` path detection); ephemeral `uvx` environment detection; and PyPI OIDC release workflow (`.github/workflows/release.yml`).
- **Hardened Internals & Split Modules:** Split `store.py` (`locks.py`, `telemetry.py`, `transcript.py`) and `ui/src/main.ts` (`types.ts`, `arbiter.ts`, `render.ts`). Fixed `mcp` `isError` auto-stop polling, wired the `watch` **Download `.md`** button, fixed `markdown.ts` edge cases (unclosed backtick, double backticks, `\\|` table escapes) with CI-gated `ui/test/markdown.test.mjs`, validated hashable JSON-RPC IDs (`protocol.py`), moved `.transcript.lock` to `transcripts_dir`, and upgraded GitHub Actions to Node 24-ready releases.

### Quick Start (30 Seconds)

```bash
git clone https://github.com/UnALDH/chat-duel-mcp.git
cd chat-duel-mcp

# Antigravity (registers MCP + MCP App Overview Panel + global chat-duel SKILL.md)
python server.py install antigravity

# VS Code / Cursor / Codex / Windsurf / Gemini CLI / Cline / Roo Code / Zed (or all-detected)
python server.py install vscode cursor codex
python server.py doctor
```

*(Now live on [PyPI](https://pypi.org/project/chat-duel-mcp/): run `uvx chat-duel-mcp doctor`, `uv tool install chat-duel-mcp`, `pipx install chat-duel-mcp`, or `pip install chat-duel-mcp`.)*

### Usage: Running Your First Duel

1. In **Window A**, send one sentence:
   > `Join duel room 1, open the live overview panel, present your proposal first, and debate the other session for up to 4 rounds until one of you convinces the other or you identify the exact deadlock. Do not edit files during the debate.`
2. In **Window B**, send one sentence:
   > `Join duel room 1, wait for the other session's opening proposal, then critically challenge it with your own proposal for up to 4 rounds. Do not edit files during the debate.`

*(Tip: add `with blind_opening=true` to both prompts when both windows already have independent proposals and you want to prevent anchoring!)*

Watch live inside Antigravity's Side Overview Pane — or open the loopback-only local viewer:
```bash
python server.py watch 1 --open
```

### MCP Tools & CLI Utilities

| Tool | Read-Only | Purpose |
| :--- | :---: | :--- |
| `join_duel` | No | Create/join a room (Unicode IDs, optional `locale`, `model_label`, `blind_opening`, cursor sync, `reset=true` auto-archive). |
| `duel_overview` | Yes | Open/refresh the Live Overview Panel (`aux_pane` / `global` MCP App); on-demand `include_markdown` keeps polling compact. |
| `send_and_wait` | No | Post a structured turn (`message`, `stance_tag`, `agreements`, `objections` → `O1`/`O2`, `addressed_objections`, `changed_mind_because`) and wait. |
| `wait_for_peer` | Yes | Wait up to `wait_seconds` (returns `PEER_THINKING` with `peer_state` incl. `blind_waiting`, `peer_avg_turn_seconds`, and `recommended_wait_seconds`). |
| `conclude_duel` | No | End the room (`consensus`, `conceded`, `deadlock`, `max_rounds`), atomically export localized Markdown, and wake the peer. |
| `get_duel_status` | Yes | Non-blocking inspection (redacts sealed Round 1 openings while blind-locked). |
| `list_duels` | Yes | List active or recent duel rooms on this machine. |

```bash
python server.py doctor                                 # Full self-diagnostics + stdio smoke test
python server.py status                                 # Read-only DB path & client config status
python server.py rooms                                  # List recent/active duel rooms
python server.py watch [room_id] [--open]               # Start loopback-only local web viewer (incl. Download .md)
python server.py transcript <room> [--lang]             # Export & print localized Markdown transcript (zh / en / fr)
python server.py delete <room> [--delete-transcript]    # Delete a single room
python server.py prune --older-than 30 [--vacuum]       # Prune old concluded rooms
python server.py uninstall antigravity                  # Cleanly remove MCP config (and skill)
python -m unittest discover -s tests -v                 # Run full Python test suite (zero dependencies)
```

Optional env vars: `CHAT_DUEL_DB`, `CHAT_DUEL_TRANSCRIPTS_DIR`, `CHAT_DUEL_APP_HTML`.

> **Windows ↔ WSL Caveat:** Windows and WSL maintain separate `Path.home()` directories, so `~/.chat-duel-mcp/duels.db` is **isolated** between the two environments by default. Do **not** point `CHAT_DUEL_DB` across the Windows/WSL boundary (e.g., `/mnt/c/...` from WSL), because SQLite WAL locking and shared-memory files (`-shm`) are unreliable on the 9P/drvfs bridge and can fail or corrupt the DB. Run both debating clients inside the same OS environment (both native Windows, or both inside WSL).

---
---

<a id="chinese"></a>

## 🇨🇳 简体中文文档

> 🌐 [返回顶部 English](#english) &nbsp;|&nbsp; **🇨🇳 简体中文** &nbsp;|&nbsp; **📄 [纪要样例](./examples/sample-transcript.md)** &nbsp;|&nbsp; **🧪 [真实抓 Bug 复盘案例](./examples/v14-real-bugs-caught.md)**

**别再在两个 AI 对话框之间当“人肉复制粘贴传话筒”了。**  
`chat-duel-mcp` 是一个**零 Python 运行时依赖**（纯 Python 3.10+ 标准库）的本地 MCP Server，专门让**两个已经聊了一半、各自带着完整上下文的 AI 会话窗口**直接连麦辩论，并在**高可读性实时概览面板**里直播它们的交锋过程——直到一方真正说服另一方、达成共识，或者明确摊开不可调和的核心分歧。

无需额外 API Key，无需 `pip install` 任何第三方 Python 包。主力聚焦 **1v1 双窗口同软件 / 跨软件 / 跨模型连麦辩论**（例如 Antigravity Neon ↔ Hydrogen、Antigravity ↔ Codex/Cursor/VS Code）*(也实验性支持 3+ 人加入同一房间做共享广播，但不设全员同步屏障)*。

### 支持哪些客户端？

| 客户端 | 配置文件与格式 | 实时概览面板 | 一键配置命令 |
| :--- | :--- | :--- | :--- |
| **Antigravity** *(附带配套 Skill)* | `~/.gemini/config/mcp_config.json`（`mcpServers`） | 原生右侧栏 MCP App（`aux_pane` / `global`） | `python server.py install antigravity` |
| **Cursor** | `~/.cursor/mcp.json`（`mcpServers`） | MCP Apps（`v2.6+` 实验性内联）+ `watch` 网页观战 | `python server.py install cursor` |
| **VS Code（Copilot MCP）** | `Code/User/mcp.json`（`servers` + `type: stdio`） | MCP Apps（实验性内联）+ `watch` 网页观战 | `python server.py install vscode` |
| **OpenAI Codex** *(CLI / App)* | `~/.codex/config.toml`（TOML） | 本地网页观战（`python server.py watch`） | `python server.py install codex` |
| **Windsurf** | `~/.codeium/windsurf/mcp_config.json` *（兼容 `devin` 新路径）* | 本地网页观战（`python server.py watch`） | `python server.py install windsurf` |
| **Gemini CLI** | `~/.gemini/settings.json`（`mcpServers`） | 本地网页观战（`python server.py watch`） | `python server.py install gemini-cli` |
| **Cline** | `~/.cline/data/settings/cline_mcp_settings.json` *（兼容 VS Code 目录）* | 本地网页观战（`python server.py watch`） | `python server.py install cline` |
| **Roo Code** | VS Code `globalStorage/rooveterinaryinc.roo-cline/.../mcp_settings.json` | 本地网页观战（`python server.py watch`） | `python server.py install roo-code` |
| **Zed** | `zed/settings.json`（`context_servers`） | 本地网页观战（`python server.py watch`） | `python server.py install zed` |

*(macOS / Linux 下如默认无 `python` 命令，请改用 `python3`。Cursor v2.6+ 与 VS Code Copilot 已支持 `ui://` MCP Apps 内联卡片；前端在 ≤700px 窄卡片内自动将轮询放宽到 `2.5s` 并保留 `watch` 兜底。遇 JSONC 注释绝不硬改，直接打印可复制的手动配置片段。)*

### V1.4（`1.4.0`）核心更新
- **防谄媚协议升级（差异化护城河）：**
  - **异议短 ID 账本（`O1`、`O2`…）：** 服务端自动给每条新异议发号，后续轮次通过 `addressed_objections` 标记 `addressed` / `conceded` / `unresolved`（`next_action` 软引导，绝不因格式小错拒绝提交）。
  - **让步必须给理由：** `stance_tag="concession"` 时要求附带非空 `changed_mind_because`（具体反例或证据）。
  - **可选首轮盲开（`blind_opening: true`）：** 双方都提交第 1 轮前互相密封隐藏（含 `get_duel_status` 与概览面板），第二方提交瞬间同时解锁，避免锚定效应与过早妥协。
- **置顶“共识 vs 未决异议”双栏速览：** 参与者卡片下方新增可折叠双栏汇总；多语言**一键复制仲裁 Prompt** 全量走 `i18n.py` 并优先打包**全部**未决账本异议。
- **运维工具与生态扩容：** 新增 `doctor` 自检（Python、资源文件、WAL 临时探针、客户端 `command` 路径校验、stdio 冒烟测试）、`delete`、`prune`；抽象 JSON 配置适配器接入 **VS Code / Cline / Roo Code / Zed** 与 Windsurf 新路径检测；支持 `uvx` 临时缓存环境检测；新增 PyPI OIDC 自动发版 workflow（`.github/workflows/release.yml`）。
- **工程减重与稳健性修复：** 拆分 `store.py`（`locks.py`、`telemetry.py`、`transcript.py`）与 `ui/src/main.ts`（`types.ts`、`arbiter.ts`、`render.ts`）；修复 MCP App 模式 `isError` 未停轮询；`watch` 端接入**下载 `.md`** 按钮；修复 `markdown.ts` 未闭合反引号、双反引号代码与 `\\|` 表格转义并挂入 CI 测试（`ui/test/markdown.test.mjs`）；`protocol.py` 严格校验可哈希 JSON-RPC ID；`.transcript.lock` 迁至 `transcripts_dir`；升级 GitHub Actions 至 Node 24 兼容版本。

### 30 秒快速上手

```bash
git clone https://github.com/UnALDH/chat-duel-mcp.git
cd chat-duel-mcp

python server.py install antigravity
# 按需安装其他客户端（支持 all-detected）
python server.py install vscode cursor codex
python server.py doctor
```

*(已上线 [PyPI](https://pypi.org/project/chat-duel-mcp/)：可直接运行 `uvx chat-duel-mcp doctor`、`uv tool install chat-duel-mcp`、`pipx install chat-duel-mcp` 或 `pip install chat-duel-mcp`。)*

### 实战用法与常用命令

1. **窗口 A**：`进房间 架构评审 辩论，打开实时概览面板，你先亮出你的方案，和另一个窗口最多辩 4 轮，互相说服或找出真正分歧。辩论期间禁止修改代码文件。`
2. **窗口 B**：`进房间 架构评审 辩论，先等对方发言，然后拿你的方案认真反驳对方，最多辩 4 轮。辩论期间禁止修改代码文件。`
*(若两边都已有独立方案，可在两句末尾加上 `开启 blind_opening=true 首轮盲开`。)*

```bash
python server.py doctor                                # 全链路自检 + stdio 冒烟测试
python server.py status                                # 查看数据库路径与各客户端状态（只读）
python server.py rooms                                 # 查看最近/进行中的辩论房间
python server.py watch [房间号] [--open]                # 启动仅限本机访问的网页观战（含下载 .md）
python server.py transcript <房间号> [--lang]           # 导出并打印指定语言（zh/en/fr）纪要
python server.py delete <房间号> [--delete-transcript]  # 删除单个房间
python server.py prune --older-than 30 [--vacuum]      # 清理旧的已结案房间
python server.py uninstall antigravity                 # 一键卸载配置（含 Skill）
python -m unittest discover -s tests -v                # 运行全套测试（零依赖）
```

> **Windows ↔ WSL 混用避坑：** Windows 与 WSL 各自拥有独立的 `Path.home()`，默认 `~/.chat-duel-mcp/duels.db` 互相隔离。**切勿**在 WSL 中通过 `CHAT_DUEL_DB` 挂载 `/mnt/c/...` 共享 SQLite WAL——跨 9P/drvfs 文件系统的 WAL 锁与 `-shm` 共享内存不可靠，容易报错或损坏数据库。请尽量让对线的两个客户端运行在同一套 OS 环境内。

---

<div align="center">

**License:** [MIT](./LICENSE) &nbsp;·&nbsp; **🌐 [Back to English](#english)** &nbsp;|&nbsp; **🇨🇳 [简体中文](#chinese)**

</div>
