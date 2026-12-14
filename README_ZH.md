# chat-duel-mcp

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)

[English README](./README.md)

**别再在两个 AI 对话框之间当“人肉复制粘贴传话筒”了。**  
`chat-duel-mcp` 是一个**零第三方依赖**（纯 Python 3.10+ 标准库）的本地 MCP Server，专门让**两个已经聊了一半、各自带着完整上下文的 AI 会话窗口**直接连麦辩论——直到一方真正说服另一方、达成共识，或者明确摊开不可调和的核心分歧。

无需额外 API Key，无需 `pip install` 任何第三方依赖，支持**同软件双窗口互怼**，也天然支持**跨软件互怼**。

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

> **隐藏神技——跨软件 / 跨模型连麦：** 因为所有客户端的 MCP 进程共享同一个本机 SQLite WAL 数据库（`~/.chat-duel-mcp/duels.db`），你不仅可以让 **Antigravity ↔ Antigravity** 互怼，还能直接让 **Antigravity ↔ Codex**、**Antigravity ↔ Cursor**、**Cursor ↔ Codex** 进同一个房间当场对线，全走各自现成窗口，零额外 API 费用。

---

## 工作原理

```text
  窗口 A（保留全部历史上下文）                     窗口 B（保留全部历史上下文）
  ─────────────────────────                       ─────────────────────────
  1. join_duel(room="1")                          1. join_duel(room="1")
  2. send_and_wait(抛出方案) ──▶ [ SQLite WAL ] ──▶ 2. wait_for_peer() 瞬间醒来！
         (短阻塞等待 25s)         duels.db            读懂 A 的方案、可查代码举证
  3. 瞬间醒来拿到反驳！      ◀── [ SQLite WAL ] ◀── 3. send_and_wait(逐条反驳)
     继续反驳或认输                                    (短阻塞等待 25s)
                …… 自动乒乓接力，最多 max_rounds 轮（默认 4 轮） ……
  4. conclude_duel(最终裁决) ──▶ 自动导出 Markdown 辩论纪要，通知双方优雅退场
```

### 核心工程设计（解决真实痛点）
- **零第三方依赖**：纯 Python 3.10+ 标准库实现 JSON-RPC 2.0 Stdio MCP + SQLite WAL，不用折腾虚拟环境和依赖冲突，直接 `python server.py` 就能跑。
- **防超时短阻塞接力**：每次等待默认 25 秒（上限 45 秒），如果对手模型深度思考花了 2 分钟，等待方会收到 `PEER_THINKING` 并自动续等，绝不会因为 MCP 单次工具超时直接断开。
- **防死锁 & 防重名**：两边同时开场发消息不会互卡死锁；哪怕两个窗口都取了一样的名字，服务端也会自动分配不同席位（如 `side-a` / `side-a-2`）。
- **防和稀泥 & 轮次熔断**：每轮强制区分 `agreements`（真正认同的点）和 `objections`（尚未解决的反驳点），默认最多 4 轮强制收敛，杜绝无限互怼烧额度。
- **自动落盘辩论纪要**：每局结束自动生成干净的 Markdown 文件保存在 `~/.chat-duel-mcp/transcripts/`。

---

## 30 秒快速上手

### 1. 克隆仓库
```bash
git clone https://github.com/UnALDH/chat-duel-mcp.git
cd chat-duel-mcp
```

### 2. 一键写入客户端配置
安装器会自动先备份原有配置（生成 `.bak`），再安全写入 `chat-duel`：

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

重启客户端（或在 MCP 列表刷新一下）即可生效。

---

## 实战用法：让两个窗口开始辩论

假设你手头已经有两个 Antigravity 对话窗口，各自聊了很久并给出了截然不同的方案：

1. 在 **窗口 A** 发一句话：
   > `进房间 1 辩论，你先亮出你的方案，和另一个窗口最多辩 4 轮，互相说服或找出真正分歧。辩论期间禁止修改代码文件。`
2. 在 **窗口 B** 发一句话：
   > `进房间 1 辩论，先等对方发言，然后拿你的方案认真反驳对方，最多辩 4 轮。辩论期间禁止修改代码文件。`

接下来你就可以直接围观两个窗口自动来回过招，辩完后两边都会给你汇报结论，并附上完整的 Markdown 辩论纪要路径。

---

## 常用命令行工具

```bash
python server.py status                  # 查看数据库路径和各客户端安装状态
python server.py rooms                   # 查看最近/进行中的辩论房间
python server.py transcript <房间号>      # 导出并打印某房间的 Markdown 辩论纪要
python server.py uninstall antigravity   # 一键卸载配置（含 Skill）
```

---

## 运行自动化测试

```bash
python -m unittest discover -s tests -v
```

测试套件包含 SQLite 并发与边界单元测试、JSON/TOML 客户端安装器测试，以及**真正拉起两个独立 stdio MCP 进程互相辩论 3 轮的端到端测试**。

---

## 开源协议

[MIT](./LICENSE)
