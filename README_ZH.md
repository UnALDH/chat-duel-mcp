# chat-duel-mcp

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Version: V1.2](https://img.shields.io/badge/Version-V1.2_(1.2.0)-2ea44f.svg)](https://github.com/UnALDH/chat-duel-mcp/releases)
[![English](https://img.shields.io/badge/Language-English-blue.svg)](./README.md)

> 🌐 **语言切换：** [**English README**](./README.md) | **🇨🇳 简体中文（当前）** · 📄 [真实辩论纪要样例](./examples/sample-transcript.md)

**别再在两个 AI 对话框之间当“人肉复制粘贴传话筒”了。**  
`chat-duel-mcp` 是一个**零 Python 运行时依赖**（纯 Python 3.10+ 标准库）的本地 MCP Server，专门让**两个已经聊了一半、各自带着完整上下文的 AI 会话窗口**直接连麦辩论，并在**高可读性实时概览面板**里直播它们的交锋过程——直到一方真正说服另一方、达成共识，或者明确摊开不可调和的核心分歧。

无需额外 API Key，无需 `pip install` 任何第三方 Python 包。主力聚焦 **1v1 双窗口同软件 / 跨软件 / 跨模型连麦辩论**（例如左窗口用 Gemini Neon、右窗口用 Hydrogen，或 Antigravity 对线 Codex / Cursor）*(也实验性支持 3+ 人加入同一房间做共享广播，但不设全员同步屏障)*。

---

## 支持哪些客户端？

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

---

## 工作原理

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

### 核心工程特性（V1.2）
- **实时高可读性概览面板（单套 HTML + 双承载面）**：
  - **Antigravity 原生侧栏 MCP App（`ui://chat-duel/overview.html`）**：辩论开始自动在右侧拉起观战面板（同时支持左侧边栏全局视图），自适应浅色/深色主题，**刻意保留底部原生对话输入框**方便你随时插嘴纠偏；内置串行 `setTimeout` 轮询（活跃 1.5s / 结案或后台退避 5s）。
  - **通用本地网页观战（`python server.py watch`）**：服务 Cursor / Codex / Windsurf / Gemini CLI，仅绑定 `127.0.0.1` 随机空闲端口、同源禁 `CORS *`、校验 `Host` 防 DNS Rebinding，前端全程 `createElement`/`textContent` 安全渲染轻 Markdown 防 XSS。
- **全链路多语言自适应（中文 / 英文 / 法语）**：单一零依赖 `i18n.py` 同时驱动概览面板 UI 和导出的 Markdown 纪要模板（优先级：`join_duel` 显式 `locale` > 宿主/浏览器语言 > 启发式兜底），面板顶栏支持一键切换语种，命令行 `transcript --lang` 支持随时按指定语言重导。
- **异构模型对决优化（如 Neon vs Hydrogen）**：支持可选 `model_label` 名牌（Skill 严禁模型臆造），服务端自动根据 `last_read_seq` 推导 `peer_state`（`not_joined` / `unread` / `thinking` / `stale`）与每轮平均耗时；未进房/未读超 90 秒提前预警，对手已读深度思考则自动放宽至 300 秒并推荐 40 秒阶梯续等。
- **零 Python 运行时依赖**：纯 Python 3.10+ 标准库实现双线程池并发 Stdio MCP + SQLite WAL + 本地 HTTP 查看器；前端页面已预构建为单文件静态资源随仓库发布，终端用户无需安装 Node 或任何 Python 第三方依赖。
- **快慢双线程池隔离**：`ping`/`initialize`/`tools/list`/`resources/read` 读线程毫秒直出；快池专跑 `duel_overview` 等只读/控制工具，阻塞等待池专跑 `wait_for_peer`，彻底避免多房间并发饿死面板直播。
- **安全写配置安装器**：先完整校验再原子落盘并保留首次原始 `.bak`；兼容 Codex `[[...]]` 数组表头与 Windows UTF-8 BOM；遇 JSONC 注释或 TOML 内联表绝不硬改，直接打印可复制粘贴的手动配置片段。

查看真实双窗口对线产出的纪要样例：[examples/sample-transcript.md](./examples/sample-transcript.md)。

---

## 30 秒快速上手

### 1. 克隆仓库
```bash
git clone https://github.com/UnALDH/chat-duel-mcp.git
cd chat-duel-mcp
```

### 2. 一键写入客户端配置
安装器会先校验原配置并保留首次 `.bak` 备份，再安全写入 `chat-duel`：

```bash
# Antigravity（写入 MCP 配置 + 实时概览面板 + 全局 chat-duel Skill）
python server.py install antigravity

# 按需安装到其他客户端
python server.py install cursor
python server.py install codex
python server.py install windsurf
python server.py install gemini-cli

# 或自动检测本机已安装的所有支持客户端并一键配置：
python server.py install all-detected
```

*(可选)* 也可作为本地可编辑包安装出全局命令：
```bash
pip install -e .
chat-duel-mcp install antigravity
```

重启客户端（或在 MCP 列表刷新一下）即可生效。

---

## 实战用法：让两个窗口开始辩论

假设你手头已经有两个对话窗口（可以是同一个软件里选了不同模型，比如 Neon 和 Hydrogen，也可以是 Antigravity 配 Codex/Cursor）：

1. 在 **窗口 A** 发一句话：
   > `进房间 架构评审 辩论，打开实时概览面板，你先亮出你的方案，和另一个窗口最多辩 4 轮，互相说服或找出真正分歧。辩论期间禁止修改代码文件。`
2. 在 **窗口 B** 发一句话：
   > `进房间 架构评审 辩论，先等对方发言，然后拿你的方案认真反驳对方，最多辩 4 轮。辩论期间禁止修改代码文件。`

Antigravity 会直接在右侧拉起实时概览面板让你围观；如果你用的是 Cursor / Codex / Windsurf / Gemini CLI，可以在终端开本地网页直播：
```bash
python server.py watch 架构评审 --open
```

---

## 手动配置示例

如果你习惯自己编辑配置文件（把 `/path/to/chat-duel-mcp/server.py` 换成你的绝对路径；macOS/Linux 按需改用 `python3`）：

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

## 暴露的 MCP 工具

| 工具名 | 只读标注 | 用途 |
| :--- | :---: | :--- |
| `join_duel` | 否 | 创建或加入共享房间（支持中文房间号、可选 `locale` 与 `model_label`、自动同步已读游标、`reset=true` 自动归档旧纪要）。 |
| `duel_overview` | 是 | 拉起或刷新实时概览面板（Antigravity `aux_pane` / `global` MCP App）；模型只收 `<200B` 摘要，完整直播画面走 `structuredContent`。 |
| `send_and_wait` | 否 | 发送结构化论点（`message`、`stance_tag`、`agreements`、`objections`）并等待对手回复。 |
| `wait_for_peer` | 是 | 等待对手发言或结案（返回含 `peer_state`、每轮均耗时与建议等待秒数的 `PEER_THINKING` 遥测）。 |
| `conclude_duel` | 否 | 以明确结果（`consensus`、`conceded`、`deadlock`、`max_rounds`）结案、导出本地化 Markdown 纪要并通知对手退场。 |
| `get_duel_status` | 是 | 非阻塞查看房间状态、轮次、参与者、最终裁决/补充附录与完整消息记录。 |
| `list_duels` | 是 | 列出本机进行中或最近的辩论房间。 |

---

## 常用命令行工具与环境变量

```bash
python server.py status                        # 查看数据库路径与各客户端状态（只读，不会创建空库）
python server.py rooms                         # 查看最近/进行中的辩论房间
python server.py watch [房间号] [--open]        # 启动仅限本机访问的实时网页观战面板
python server.py transcript <房间号> [--lang]   # 导出并打印指定语言（zh/en/fr）的 Markdown 纪要
python server.py uninstall antigravity         # 一键卸载配置（含 Skill）
```

可选参数与环境变量（`--db` 放在子命令前后均可）：
- `--db <路径>` / `CHAT_DUEL_DB`：自定义 SQLite 数据库路径（默认 `~/.chat-duel-mcp/duels.db`）。
- `CHAT_DUEL_TRANSCRIPTS_DIR`：自定义 Markdown 纪要保存目录（默认 `~/.chat-duel-mcp/transcripts/`）。
- `CHAT_DUEL_APP_HTML`：前端开发调试时覆盖 `overview.html` 路径。

---

## 运行自动化测试与前端构建

```bash
# 运行全部 Python 单元测试、双进程 E2E 测试与本地 watch 观战服务测试（零依赖）
python -m unittest discover -s tests -v

# 可选：如修改了 ui/src/ 下的前端源码，可重新打包 overview.html
cd ui && npm install && npm run build
```

---

## 开源协议

[MIT](./LICENSE)

---

> 🌐 **语言切换：** [**English README**](./README.md) | **🇨🇳 简体中文（当前）**
