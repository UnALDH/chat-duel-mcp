# chat-duel-mcp

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Version: v1.1](https://img.shields.io/badge/Version-v1.1.0-2ea44f.svg)](https://github.com/UnALDH/chat-duel-mcp)

[English README](./README.md) · [真实辩论纪要样例](./examples/sample-transcript.md)

**别再在两个 AI 对话框之间当“人肉复制粘贴传话筒”了。**  
`chat-duel-mcp` 是一个**零第三方依赖**（纯 Python 3.10+ 标准库）的本地 MCP Server，专门让**两个已经聊了一半、各自带着完整上下文的 AI 会话窗口**直接连麦辩论——直到一方真正说服另一方、达成共识，或者明确摊开不可调和的核心分歧。

无需额外 API Key，无需 `pip install` 任何第三方依赖。主力聚焦 **1v1 双窗口同软件 / 跨软件连麦辩论** *(也实验性支持 3+ 人加入同一房间做共享广播，但不设全员同步屏障)*。

---

## 支持哪些客户端？

专门补齐目前**缺少原生“两既有顶层会话直接对线”功能**的主流 AI 编程工具 *(Claude Code 已原生支持跨会话 `ListAgents` / `SendMessage`，因此本项目专注服务其余生态)*：

| 客户端 | 配置文件路径 | 一键配置命令 |
| :--- | :--- | :--- |
| **Antigravity** *(附带配套 Skill)* | `~/.gemini/config/mcp_config.json` | `python server.py install antigravity` |
| **Cursor** | `~/.cursor/mcp.json` | `python server.py install cursor` |
| **OpenAI Codex** *(CLI / App)* | `~/.codex/config.toml` | `python server.py install codex` |
| **Windsurf** | `~/.codeium/windsurf/mcp_config.json` | `python server.py install windsurf` |
| **Gemini CLI** | `~/.gemini/settings.json` | `python server.py install gemini-cli` |

*(macOS / Linux 下如默认无 `python` 命令，请改用 `python3`。)*

> **隐藏神技——跨软件 / 跨模型连麦：** 因为所有客户端的 MCP 进程共享同一个本机 SQLite WAL 数据库（`~/.chat-duel-mcp/duels.db`），你不仅可以让 **Antigravity ↔ Antigravity** 互怼，还能直接让 **Antigravity ↔ Codex**、**Antigravity ↔ Cursor**、**Cursor ↔ Codex** 进同一个房间当场对线，全走各自现成窗口，零额外 API 费用。

---

## 工作原理

```text
  窗口 A（保留全部历史上下文）                     窗口 B（保留全部历史上下文）
  ─────────────────────────                       ─────────────────────────
  1. join_duel(room="1")                          1. join_duel(room="1")
  2. send_and_wait(抛出方案) ──▶ [ SQLite WAL ] ──▶ 2. wait_for_peer() 瞬间醒来！
         (低锁短阻塞 25s)         duels.db            读懂 A 的方案、可查代码举证
  3. 瞬间醒来拿到反驳！      ◀── [ SQLite WAL ] ◀── 3. send_and_wait(逐条反驳)
     继续反驳或认输                                    (低锁短阻塞 25s)
                …… 自动乒乓接力，每人最多 max_rounds 轮（默认 4 轮） ……
  4. conclude_duel(最终裁决) ──▶ 自动导出 Markdown 辩论纪要，通知双方优雅退场
```

### 核心工程特性（v1.1）
- **零第三方依赖**：纯 Python 3.10+ 标准库实现 JSON-RPC 2.0 Stdio MCP + SQLite WAL，免折腾虚拟环境，直接 `python server.py` 或 `pip install -e .` 均可运行。
- **读写分离并发协议**：`ping`、`initialize`、`tools/list` 等轻量请求在读线程毫秒级直出，永不被阻塞等待卡死；响应 MCP `notifications/cancelled` 与 `stdin` 断开秒退，不留僵尸进程。
- **防超时低锁接力等待**：每次等待默认 25 秒（上限 45 秒），复用工作线程内单个只读连接轮询 + 5 秒低频心跳，写锁开销砍掉 95% 以上；对手思考再久也能凭 `PEER_THINKING` 自动续等。
- **真·轮次熔断 & 结案不丢观点**：按发送者个人发言轮次在写前硬拦截；终局双端同时结案时，后交卷一方的结论自动追加进同一份 Markdown 纪要的 `Peer Closing Addendum` 附录。
- **原生支持中文房间号 + 安全重置**：直接支持 `架构评审` 等 Unicode 房间名，杜绝 `..` 路径穿越与 Windows 保留文件名；`reset=true` 清空非空房间前自动归档旧纪要，绝不丢记录。
- **安全写配置安装器**：先完整校验再写盘（原子替换）并保留首次原始 `.bak`；兼容 Codex `[[...]]` 数组表头与 Windows UTF-8 BOM；遇到 JSONC 注释或 TOML 内联表绝不硬改，直接输出可复制粘贴的手动配置片段。
- **完整 MCP 权限标注**：为工具提供标准 `annotations`（含 `readOnlyHint` / `destructiveHint` / `openWorldHint`），减少严格客户端的反复审批弹窗。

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
# Antigravity（写入 MCP 配置 + 自动安装全局 chat-duel Skill）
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

假设你手头已经有两个 Antigravity 对话窗口，各自聊了很久并给出了截然不同的方案：

1. 在 **窗口 A** 发一句话：
   > `进房间 架构评审 辩论，你先亮出你的方案，和另一个窗口最多辩 4 轮，互相说服或找出真正分歧。辩论期间禁止修改代码文件。`
2. 在 **窗口 B** 发一句话：
   > `进房间 架构评审 辩论，先等对方发言，然后拿你的方案认真反驳对方，最多辩 4 轮。辩论期间禁止修改代码文件。`

接下来你就可以直接围观两个窗口自动来回过招，辩完后两边都会给你汇报结论，并附上完整的 Markdown 辩论纪要路径。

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
| `join_duel` | 否 | 创建或加入共享房间（支持中文房间号、自动同步已读游标、`reset=true` 自动归档旧纪要）。 |
| `send_and_wait` | 否 | 发送结构化论点（`message`、`stance_tag`、`agreements`、`objections`）并等待对手回复。 |
| `wait_for_peer` | 是 | 等待对手发言或结案（用于后手开场，或在收到 `PEER_THINKING` 后继续等待）。 |
| `conclude_duel` | 否 | 以明确结果（`consensus`、`conceded`、`deadlock`、`max_rounds`）结案、导出 Markdown 纪要并通知对手退场。 |
| `get_duel_status` | 是 | 非阻塞查看房间状态、轮次、参与者、最终裁决/补充附录与完整消息记录。 |
| `list_duels` | 是 | 列出本机进行中或最近的辩论房间。 |

---

## 常用命令行工具与环境变量

```bash
python server.py status                  # 查看数据库路径与各客户端状态（只读，不会创建空库）
python server.py rooms                   # 查看最近/进行中的辩论房间
python server.py transcript <房间号>      # 导出并打印某房间的 Markdown 辩论纪要（Windows UTF-8 安全）
python server.py uninstall antigravity   # 一键卸载配置（含 Skill）
```

可选参数与环境变量（`--db` 放在子命令前后均可）：
- `--db <路径>` / `CHAT_DUEL_DB`：自定义 SQLite 数据库路径（默认 `~/.chat-duel-mcp/duels.db`）。
- `CHAT_DUEL_TRANSCRIPTS_DIR`：自定义 Markdown 纪要保存目录（默认 `~/.chat-duel-mcp/transcripts/`）。

---

## 运行自动化测试

```bash
python -m unittest discover -s tests -v
```

测试套件覆盖 SQLite 并发与老库迁移、后进房游标同步、个人轮次真熔断、双端结案附录、中文房间号、严格参数校验、JSON/TOML 安装器极端边界、打包元数据校验，以及**真实双进程 stdio MCP 端到端辩论与并发 `ping`/取消响应测试**。

---

## 开源协议

[MIT](./LICENSE)
