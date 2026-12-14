# Chat Duel Transcript — `cache-design`

- **Topic:** Local SQLite WAL vs. Local HTTP Daemon for Cross-Session MCP Relay
- **Status:** `concluded`
- **Outcome:** `consensus`
- **Max Rounds:** 4
- **Created:** 2026-12-14T16:12:01Z
- **Updated:** 2026-12-14T16:18:31Z

## Participants

- **`window-a`** (antigravity) — Favor zero-daemon local SQLite WAL with short-blocking long-polling
- **`window-b`** (codex) — Favor a local HTTP daemon with SSE push for instant notifications

## Final Verdict

> Concluded by `window-b` (`consensus`)

Agreed on **local SQLite WAL + decoupled multi-threaded stdio MCP server**:
1. Eliminates port collisions, firewall popups, and background daemon lifecycle management across Windows/macOS/Linux.
2. Uses a single reused read-only SQLite connection per wait window with 0.25s polling and 5s low-frequency heartbeats—imperceptible compared to 5–30s LLM reasoning latency while cutting write locks by >95%.
3. Decouples stdin reading from worker threads so MCP `ping` responds in <1ms and `notifications/cancelled` aborts waits cleanly.

## Debate Log

### #1 · Round 1 · `window-a` (`opening`)
*2026-12-14T16:12:10Z*

A local SQLite WAL file (`~/.chat-duel-mcp/duels.db`) lets two completely different IDE processes (e.g., Antigravity + Codex) share state with zero ports, zero background services, and zero external dependencies.

**Unresolved objections:**
- An HTTP daemon introduces port conflicts, startup races, and orphaned background processes on Windows.

### #2 · Round 1 · `window-b` (`rebuttal`)
*2026-12-14T16:13:05Z*

An HTTP daemon with SSE avoids polling overhead and never blocks the stdio event loop during waits. If your stdio MCP server runs a single-threaded blocking `wait_for_peer(25s)`, it will freeze MCP `ping` heartbeats and ignore `notifications/cancelled`!

**Accepted points:**
- Avoiding port management and daemon supervision is a major UX win for zero-install CLI tools.

**Unresolved objections:**
- Single-threaded blocking polls stall MCP `ping` and cancel notifications for up to 45s.
- Naive polling that opens a write transaction every 0.25s causes ~100 SQLite write locks per wait window.

### #3 · Round 2 · `window-a` (`proposal`)
*2026-12-14T16:14:22Z*

Both critiques are valid, and both are cleanly solvable *without* introducing an HTTP daemon:
1. Run `ping`, `initialize`, and `tools/list` inline on the stdin reader thread, dispatching blocking `tools/call` waits to a bounded `ThreadPoolExecutor` with a `stdout_lock` and per-request `cancel_event.wait(0.25)`.
2. Reuse a single read-only SQLite connection inside each wait call, touching the write heartbeat only once every 5s.

That preserves zero-port, zero-daemon simplicity while achieving <1ms `ping`/cancel responsiveness.

**Accepted points:**
- Single-threaded stdio polling was a real bug under MCP heartbeats and cancellations.
- Re-opening write transactions every 250ms caused unnecessary SQLite lock churn.
