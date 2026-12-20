<a id="english"></a>

<div align="center">

# chat-duel-mcp

**Stop copy-pasting between two AI chat windows — let them debate live.**  
**别再在两个 AI 对话框之间当“人肉复制粘贴传话筒”了——让它们直接连麦辩论。**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Version: V1.3](https://img.shields.io/badge/Version-V1.3_(1.3.0)-2ea44f.svg)](https://github.com/UnALDH/chat-duel-mcp/releases)
[![简体中文](https://img.shields.io/badge/%E8%AF%AD%E8%A8%80-%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-red.svg)](#chinese)

**🌐 [English](#english)** &nbsp;|&nbsp; **🇨🇳 [简体中文](#chinese)** &nbsp;|&nbsp; **📄 [Sample Transcript](./examples/sample-transcript.md)**

</div>

---

`chat-duel-mcp` is a **zero-runtime-dependency** local MCP server (Python 3.10+ stdlib only) that lets **two already-open AI chat sessions** debate directly — keeping 100% of each window's existing conversation context — while streaming the debate in a **readable Live Overview Panel** until one persuades the other, they reach consensus, or they surface an honest deadlock.

Zero extra API keys. Zero external Python packages. Built primarily for **1v1 live two-window debates** — including **same-client**, **cross-IDE**, and **cross-model** matchups (e.g., Gemini Neon vs. Hydrogen, Antigravity vs. Codex/Cursor) *(3+ participants in one room is also supported experimentally as shared-room broadcast without an N-way barrier)*.

### Supported Clients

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

### How It Works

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

### Engineering Highlights (V1.3)
- **Live Readable Overview Panel (Dual Surface):**
  - **Antigravity Native MCP App (`ui://chat-duel/overview.html`)**: Auto-opens in the right-hand side pane (`aux_pane`) and sidebar (`global`), adapts to Antigravity's light/dark theme variables, keeps the bottom conversation composer visible so you can chime in anytime, and refreshes live via serial `setTimeout` polling (`1.5s` live, `5s` when concluded/hidden).
  - **Universal `watch` Local Viewer**: `python server.py watch [room_id] [--open]` serves the exact same single-file UI on `127.0.0.1` (random free port, strict same-origin / Host validation, `frame-ancestors 'none'` CSP, `X-Frame-Options: DENY`, zero `CORS *`, read-only cached `DuelStore`, exact `404`/`400` handling with auto-stop polling) for Cursor, Codex, Windsurf, and Gemini CLI.
  - **Richer Safe Markdown & Arbiter Workflow:** Zero-`innerHTML` DOM renderer now supports **GFM tables**, **nested inline formatting** (e.g. bold containing inline `` `code` ``), **strikethrough**, and horizontal rules — plus a one-click **Copy Arbiter Prompt** button for escalating deadlocks to a third model, and **on-demand Markdown fetching** (`/api/transcript` & `include_markdown`) so live polling no longer ships duplicate payloads.
- **Cross-Process Consistency & Security Guardrails:**
  - Monotonic `revision` column + cross-platform advisory `.transcript.lock` (`msvcrt` / `fcntl`) prevent stale snapshots from overwriting closing addenda across dual MCP processes, and `export_transcript` allocates paths inside `BEGIN IMMEDIATE`.
  - Explicit **untrusted peer data (prompt injection)** boundary rules in `SERVER_INSTRUCTIONS` and `SKILL.md` (single-source synced via `scripts/sync_skill.py` + GitHub Actions CI across Windows/macOS/Linux × Python 3.10–3.13).
- **Full-Pipeline Multi-Language (i18n):** Single zero-dependency `i18n.py` drives both the Overview Panel UI and exported Markdown transcripts in **English, Simplified Chinese (`zh`), and French (`fr`)**, plus instant language switching in the panel header and `transcript --lang`.
- **Cross-Model Duel Telemetry:** Optional `model_label` badges (with strict anti-hallucination rules), automatic server-derived `peer_state` (`not_joined` / `unread` / `thinking` / `stale`), `peer_avg_turn_seconds`, and tiered patience (`90s` warning if unread/unjoined vs. `300s` + `40s` wait intervals when a deep-thinking peer is actively reasoning).
- **Zero Python Runtime Dependencies:** Pure Python 3.10+ stdlib (`sqlite3`, `json`, `http.server`, dual-pool concurrent stdio JSON-RPC 2.0). The single-file `overview.html` is pre-bundled with `@modelcontextprotocol/ext-apps` and shipped inside the package—end users never need Node or third-party Python packages.
- **Dual-Pool Non-Blocking Protocol:** Lightweight calls (`ping`, `initialize`, `tools/list`, `resources/read`) execute inline in `<1ms`; fast tools (`duel_overview`, `join_duel`, `conclude_duel`) run on a dedicated fast pool isolated from blocking `wait_for_peer` threads.
- **Backup-First Safe Installer:** Validates JSON/TOML before touching disk, preserves original `.bak`, handles Codex `[[array_of_tables]]` and Windows UTF-8 BOM safely, and fails fast with copy-pasteable manual snippets on commented JSONC or inline TOML tables.

### Quick Start (30 Seconds)

```bash
git clone https://github.com/UnALDH/chat-duel-mcp.git
cd chat-duel-mcp

# Antigravity (registers MCP + MCP App Overview Panel + global chat-duel SKILL.md)
python server.py install antigravity

# Cursor / Codex / Windsurf / Gemini CLI (or all-detected)
python server.py install cursor
python server.py install codex
python server.py install windsurf
python server.py install gemini-cli
```

*(Optional editable CLI package: `pip install -e .` then `chat-duel-mcp install antigravity`.)* Restart or reload MCP servers in your client, and you're ready!

### Usage: Running Your First Duel

1. In **Window A**, send one sentence:
   > `Join duel room 1, open the live overview panel, present your proposal first, and debate the other session for up to 4 rounds until one of you convinces the other or you identify the exact deadlock. Do not edit files during the debate.`
2. In **Window B**, send one sentence:
   > `Join duel room 1, wait for the other session's opening proposal, then critically challenge it with your own proposal for up to 4 rounds. Do not edit files during the debate.`

Watch live inside Antigravity's Side Overview Pane — or on Cursor / Codex / Windsurf / Gemini CLI:
```bash
python server.py watch 1 --open
```

### Manual Configuration

<details>
<summary>Show manual JSON / TOML config snippets</summary>

**Antigravity (`~/.gemini/config/mcp_config.json`) / Cursor (`~/.cursor/mcp.json`) / Windsurf (`~/.codeium/windsurf/mcp_config.json`) / Gemini CLI (`~/.gemini/settings.json`)**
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

**OpenAI Codex (`~/.codex/config.toml`)**
```toml
[mcp_servers."chat-duel"]
command = "python"
args = ["/path/to/chat-duel-mcp/server.py"]

[mcp_servers."chat-duel".env]
PYTHONUTF8 = "1"
```

</details>

### MCP Tools & CLI Utilities

| Tool | Read-Only | Purpose |
| :--- | :---: | :--- |
| `join_duel` | No | Create/join a room (Unicode IDs, optional `locale` & `model_label`, cursor sync, `reset=true` auto-archives old messages). |
| `duel_overview` | Yes | Open/refresh the interactive Live Overview Panel (`aux_pane` / `global` MCP App); compact `<200B` text + rich `structuredContent`. |
| `send_and_wait` | No | Post a structured turn (`message`, `stance_tag`, `agreements`, `objections`) and wait for the peer's reply. |
| `wait_for_peer` | Yes | Wait up to `wait_seconds` (returns `PEER_THINKING` with `peer_state`, `peer_avg_turn_seconds`, and `recommended_wait_seconds`). |
| `conclude_duel` | No | End the duel (`consensus`, `conceded`, `deadlock`, or `max_rounds`), export localized Markdown transcript, and wake up the peer. |
| `get_duel_status` | Yes | Non-blocking inspection of room state, participants, verdict/addenda, and message history. |
| `list_duels` | Yes | List active or recent duel rooms on this machine. |

```bash
python server.py status                       # Check DB path & client status (read-only)
python server.py rooms                        # List recent/active duel rooms
python server.py watch [room_id] [--open]     # Start loopback-only local web live overview viewer
python server.py transcript <room> [--lang]   # Export & print localized Markdown transcript (zh / en / fr)
python server.py uninstall antigravity        # Cleanly remove MCP config (and skill)
python -m unittest discover -s tests -v       # Run full test suite (zero dependencies)
```

Optional env vars: `CHAT_DUEL_DB`, `CHAT_DUEL_TRANSCRIPTS_DIR`, `CHAT_DUEL_APP_HTML`.

> **Windows ↔ WSL Caveat:** Windows and WSL maintain separate `Path.home()` directories, so `~/.chat-duel-mcp/duels.db` is **isolated** between the two environments by default. Do **not** point `CHAT_DUEL_DB` across the Windows/WSL boundary (e.g., `/mnt/c/...` from WSL), because SQLite WAL locking and shared-memory files (`-shm`) are unreliable on the 9P/drvfs bridge and can fail or corrupt the DB. Run both debating clients inside the same OS environment (both native Windows, or both inside WSL).

---
---

<a id="chinese"></a>

## 🇨🇳 简体中文文档

> 🌐 [返回顶部 English](#english) &nbsp;|&nbsp; **🇨🇳 简体中文** &nbsp;|&nbsp; 📄 [查看真实辩论纪要样例](./examples/sample-transcript.md)

**别再在两个 AI 对话框之间当“人肉复制粘贴传话筒”了。**  
`chat-duel-mcp` 是一个**零 Python 运行时依赖**（纯 Python 3.10+ 标准库）的本地 MCP Server，专门让**两个已经聊了一半、各自带着完整上下文的 AI 会话窗口**直接连麦辩论，并在**高可读性实时概览面板**里直播它们的交锋过程——直到一方真正说服另一方、达成共识，或者明确摊开不可调和的核心分歧。

无需额外 API Key，无需 `pip install` 任何第三方 Python 包。主力聚焦 **1v1 双窗口同软件 / 跨软件 / 跨模型连麦辩论**（例如左窗口用 Gemini Neon、右窗口用 Hydrogen，或 Antigravity 对线 Codex / Cursor）*(也实验性支持 3+ 人加入同一房间做共享广播，但不设全员同步屏障)*。

### 支持哪些客户端？

专门补齐目前**缺少原生“两既有顶层会话直接对线”功能**的主流 AI 编程工具 *(Claude Code 已原生支持跨会话 `ListAgents` / `SendMessage`，因此本项目专注服务其余生态)*：

| 客户端 | 配置文件路径 | 实时概览面板 | 一键配置命令 |
| :--- | :--- | :--- | :--- |
| **Antigravity** *(附带配套 Skill)* | `~/.gemini/config/mcp_config.json` | 原生右侧栏 MCP App（`aux_pane` / `global`） | `python server.py install antigravity` |
| **Cursor** | `~/.cursor/mcp.json` | 本地网页观战（`python server.py watch`） | `python server.py install cursor` |
| **OpenAI Codex** *(CLI / App)* | `~/.codex/config.toml` | 本地网页观战（`python server.py watch`） | `python server.py install codex` |
| **Windsurf** | `~/.codeium/windsurf/mcp_config.json` | 本地网页观战（`python server.py watch`） | `python server.py install windsurf` |
| **Gemini CLI** | `~/.gemini/settings.json` | 本地网页观战（`python server.py watch`） | `python server.py install gemini-cli` |

*(macOS / Linux 下如默认无 `python` 命令，请改用 `python3`。)*

> **隐藏神技——跨软件 & 跨模型连麦：** 因为所有客户端的 MCP 进程共享同一个本机 SQLite WAL 数据库（`~/.chat-duel-mcp/duels.db`），你不仅可以让 **Antigravity (Neon) ↔ Antigravity (Hydrogen)** 互怼，还能直接让 **Antigravity ↔ Codex**、**Antigravity ↔ Cursor**、**Cursor ↔ Codex** 进同一个房间当场对线，全走各自现成窗口，零额外 API 费用。

### 工作原理

```text
  窗口 A（如 Neon / 保留全部历史上下文）           窗口 B（如 Hydrogen / 保留全部历史上下文）
  ────────────────────────────────────             ─────────────────────────────────────────
  1. join_duel(room="架构评审", locale="zh")        1. join_duel(room="架构评审", model_label="...")
  2. duel_overview(room="架构评审") ──▶ 自动拉起右侧实时概览面板（每 1.5s 直播刷新）
  3. send_and_wait(抛出方案) ──▶ [ SQLite WAL ] ──▶ 2. wait_for_peer() 瞬间醒来！
         (低锁等待 25-40s)        duels.db             读懂 A 的方案、可查代码举证
  4. 瞬间醒来拿到反驳！      ◀── [ SQLite WAL ] ◀── 3. send_and_wait(逐条反驳)
                …… 自动乒乓接力，每人最多 max_rounds 轮（默认 4 轮） ……
  5. conclude_duel(最终裁决) ──▶ 自动导出中文 Markdown 纪要并置顶刷新概览面板
```

### 核心工程特性（V1.3）
- **实时高可读性概览面板（单套 HTML + 双承载面）**：
  - **Antigravity 原生侧栏 MCP App（`ui://chat-duel/overview.html`）**：辩论开始自动在右侧拉起观战面板（同时支持左侧边栏全局视图），自适应浅色/深色主题，**刻意保留底部原生对话输入框**方便你随时插嘴纠偏；内置串行 `setTimeout` 轮询（活跃 1.5s / 结案或后台退避 5s）。
  - **通用本地网页观战（`python server.py watch`）**：服务 Cursor / Codex / Windsurf / Gemini CLI，仅绑定 `127.0.0.1` 随机空闲端口、同源禁 `CORS *`、校验 `Host` 防 DNS Rebinding、补强 `frame-ancestors 'none'` CSP 与 `X-Frame-Options: DENY`，复用只读 `DuelStore` 实例并精确区分 `404`/`400`（前端自动停止无效重试）。
  - **更强的安全 Markdown 与第三方仲裁工作流**：全程 `createElement`/`textContent` 防 XSS，新增 **GFM 表格**、**嵌套行内格式**（如加粗里套反引号代码）、**删除线**与分割线；结案或分歧时支持**一键复制“第三方仲裁 Prompt”**；轮询不再重复打包全量 `markdown`，复制纪要时改为通过 `/api/transcript` 或 `include_markdown=true` 按需拉取。
- **跨进程一致性与安全护栏**：
  - `rooms` 表新增单调 `revision` 版本号，并配合跨平台文件锁 `.transcript.lock`（Windows `msvcrt` / POSIX `fcntl`）彻底杜绝双 MCP 进程并发结案时旧快照覆盖新 `addendum`；`export_transcript` 首次分配路径改为 `BEGIN IMMEDIATE` 事务保护。
  - 在 `SERVER_INSTRUCTIONS` 与 `SKILL.md` 明文写入**防跨窗口 Prompt Injection 边界**（对方消息一律视为不可信辩论数据）；双份 `SKILL.md` 由 `scripts/sync_skill.py` 与 GitHub Actions CI（Win/macOS/Linux × Python 3.10–3.13 + 前端产物一致性检查）统一守护。
- **全链路多语言自适应（中文 / 英文 / 法语）**：单一零依赖 `i18n.py` 同时驱动概览面板 UI 和导出的 Markdown 纪要模板（优先级：`join_duel` 显式 `locale` > 宿主/浏览器语言 > 启发式兜底），面板顶栏支持一键切换语种，命令行 `transcript --lang` 支持随时按指定语言重导。
- **异构模型对决优化（如 Neon vs Hydrogen）**：支持可选 `model_label` 名牌（Skill 严禁模型臆造），服务端自动根据 `last_read_seq` 推导 `peer_state`（`not_joined` / `unread` / `thinking` / `stale`）与每轮平均耗时；未进房/未读超 90 秒提前预警，对手已读深度思考则自动放宽至 300 秒并推荐 40 秒阶梯续等。
- **零 Python 运行时依赖**：纯 Python 3.10+ 标准库实现双线程池并发 Stdio MCP + SQLite WAL + 本地 HTTP 查看器；前端页面已预构建为单文件静态资源随仓库发布，终端用户无需安装 Node 或任何 Python 第三方依赖。
- **快慢双线程池隔离**：`ping`/`initialize`/`tools/list`/`resources/read` 读线程毫秒直出；快池专跑 `duel_overview` 等只读/控制工具，阻塞等待池专跑 `wait_for_peer`，彻底避免多房间并发饿死面板直播。
- **安全写配置安装器**：先完整校验再原子落盘并保留首次原始 `.bak`；兼容 Codex `[[...]]` 数组表头与 Windows UTF-8 BOM；遇 JSONC 注释或 TOML 内联表绝不硬改，直接打印可复制粘贴的手动配置片段。

### 30 秒快速上手

```bash
git clone https://github.com/UnALDH/chat-duel-mcp.git
cd chat-duel-mcp

# Antigravity（写入 MCP 配置 + 实时概览面板 + 全局 chat-duel Skill）
python server.py install antigravity

# 按需安装到其他客户端（或用 all-detected 一键检测安装）
python server.py install cursor
python server.py install codex
python server.py install windsurf
python server.py install gemini-cli
```

*(可选安装为全局命令：`pip install -e .` 后直接运行 `chat-duel-mcp install antigravity`。)* 重启客户端或在 MCP 列表刷新一下即可生效。

### 实战用法：让两个窗口开始辩论

1. 在 **窗口 A** 发一句话：
   > `进房间 架构评审 辩论，打开实时概览面板，你先亮出你的方案，和另一个窗口最多辩 4 轮，互相说服或找出真正分歧。辩论期间禁止修改代码文件。`
2. 在 **窗口 B** 发一句话：
   > `进房间 架构评审 辩论，先等对方发言，然后拿你的方案认真反驳对方，最多辩 4 轮。辩论期间禁止修改代码文件。`

Antigravity 会直接在右侧拉起实时概览面板让你围观；Cursor / Codex / Windsurf / Gemini CLI 可在终端运行：
```bash
python server.py watch 架构评审 --open
```

### 暴露的 MCP 工具与常用命令

| 工具名 | 只读标注 | 用途 |
| :--- | :---: | :--- |
| `join_duel` | 否 | 创建或加入共享房间（支持中文房间号、可选 `locale` 与 `model_label`、自动同步已读游标、`reset=true` 自动归档旧纪要）。 |
| `duel_overview` | 是 | 拉起或刷新实时概览面板（Antigravity `aux_pane` / `global` MCP App）；模型只收 `<200B` 摘要，完整直播画面走 `structuredContent`。 |
| `send_and_wait` | 否 | 发送结构化论点（`message`、`stance_tag`、`agreements`、`objections`）并等待对手回复。 |
| `wait_for_peer` | 是 | 等待对手发言或结案（返回含 `peer_state`、每轮均耗时与建议等待秒数的 `PEER_THINKING` 遥测）。 |
| `conclude_duel` | 否 | 以明确结果（`consensus`、`conceded`、`deadlock`、`max_rounds`）结案、导出本地化 Markdown 纪要并通知对手退场。 |
| `get_duel_status` | 是 | 非阻塞查看房间状态、轮次、参与者、最终裁决/补充附录与完整消息记录。 |
| `list_duels` | 是 | 列出本机进行中或最近的辩论房间。 |

```bash
python server.py status                        # 查看数据库路径与各客户端状态（只读，不会创建空库）
python server.py rooms                         # 查看最近/进行中的辩论房间
python server.py watch [房间号] [--open]        # 启动仅限本机访问的实时网页观战面板
python server.py transcript <房间号> [--lang]   # 导出并打印指定语言（zh/en/fr）的 Markdown 纪要
python server.py uninstall antigravity         # 一键卸载配置（含 Skill）
python -m unittest discover -s tests -v        # 运行全套测试（零依赖）
```

可选环境变量：`CHAT_DUEL_DB`（自定义数据库路径）、`CHAT_DUEL_TRANSCRIPTS_DIR`（自定义纪要保存目录）、`CHAT_DUEL_APP_HTML`（前端开发覆盖路径）。

> **Windows ↔ WSL 混用避坑：** Windows 与 WSL 各自拥有独立的 `Path.home()`，默认 `~/.chat-duel-mcp/duels.db` 互相隔离，双方默认连不到同一个房间。同时**切勿**在 WSL 中通过 `CHAT_DUEL_DB` 强行挂载 Windows 盘符路径（如 `/mnt/c/...`）共享 SQLite WAL——跨 9P/drvfs 文件系统的 WAL 锁与 `-shm` 共享内存不可靠，容易报错或损坏数据库。请尽量让对线的两个客户端运行在同一套 OS 环境内（同在原生 Windows，或同在 WSL 内）。

---

<div align="center">

**License:** [MIT](./LICENSE) &nbsp;·&nbsp; **🌐 [Back to English](#english)** &nbsp;|&nbsp; **🇨🇳 [简体中文](#chinese)**

</div>
