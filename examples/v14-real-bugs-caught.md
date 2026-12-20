# Real Bugs Caught by Independent Review (V1.3 → V1.4 Case Study)

> **Transparency note:** Rather than inventing synthetic benchmarks, this log records **real, reproducible bugs** caught during multi-pass independent code reviews and automated tests while hardening `chat-duel-mcp` itself (all fixed in V1.3 / V1.4 with regression tests).

| # | Bug Caught | Why a Single Self-Pass Missed It | Fix & Regression Test |
| :- | :--- | :--- | :--- |
| 1 | **Dual-process cold-start `sqlite3.OperationalError: database is locked`** | Single-process unit tests never triggered simultaneous `PRAGMA journal_mode = WAL;` switches on a brand-new DB file. | Added `.init.lock` cross-process advisory lock + `journal_mode` pre-check + retry backoff (`store.py`). Verified across 12-cell Win/macOS/Linux CI matrix. |
| 2 | **Stale transcript overwrite across dual MCP processes** | Process-local `threading.Lock()` looked sufficient in isolation, and second-level `updated_at` timestamps collide within the same second. | Added monotonic `revision` column + cross-platform `.transcript.lock` (`msvcrt`/`fcntl`) bound to `transcripts_dir` + `BEGIN IMMEDIATE` path allocation in `export_transcript`. |
| 3 | **Late-joiner cursor leak under `blind_opening`** | Standard cursor sync sets `last_read_seq = MAX(seq)` on join; under blind opening, that would mark the peer's sealed Round 1 opening as already read and prevent unlock delivery! | Sync `last_read_seq` only up to the last unsealed message while `blind_locked=True` so both sides receive each other's Round 1 simultaneously upon unlock. |
| 4 | **`mcp` mode kept polling forever on `isError: true`** | HTTP `watch` handled `404`/`400` cleanly, but the MCP App iframe branch only checked `res?.structuredContent`, ignoring `isError`. | Extracted `isError` message, mapped `404`/`400`, halted auto-poll immediately, and showed a Retry button (`ui/src/main.ts`). |
| 5 | **Markdown parser edge cases (unclosed backtick, double backtick, `\\|`)** | Happy-path tests only used closed single-backtick spans and simple `\|` table escapes. | Upgraded to CommonMark-style exact-length backtick matching and backslash parity counting in `ui/src/markdown.ts`; added CI-gated `ui/test/markdown.test.mjs`. |

## Why This Matters vs. Single-Window Self-Review

In a single conversation window, the author model shares the same blind spots and assumptions that produced the code (e.g., "I already wrote a lock, so concurrency is fine"). Bringing in a **second independent window/model with fresh or opposing context** — enforced by `blind_opening` and tracked by the **Objection Ledger (`O1`, `O2`, ...)** — forces concrete counterexamples (`changed_mind_because`) instead of polite agreement.

*(Measured V1.3 CI runtime across all 12 OS × Python 3.10–3.13 jobs + UI bundle/wheel check: ~3m04s wall time, zero external Python runtime dependencies.)*
