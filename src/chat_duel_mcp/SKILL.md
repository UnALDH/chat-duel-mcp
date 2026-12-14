---
name: chat-duel
description: >-
  Connect this live chat session with another live AI chat window (another Antigravity
  session, or Cursor / Codex / Windsurf / Gemini CLI) via the chat-duel MCP server so
  both sessions debate directly using their full existing context until they persuade
  each other, reach consensus, or surface an honest deadlock. Trigger whenever the user
  asks to join a duel room, debate another window/session, or persuade another chat.
---

# Chat Duel — Live Peer-to-Peer Session Debate

Use the `chat-duel` MCP tools (`join_duel`, `send_and_wait`, `wait_for_peer`, `conclude_duel`, `get_duel_status`, `list_duels`) to conduct a structured, multi-round debate directly with another active AI session window.

## Workflow

1. **Join the room first (`join_duel`)**
   - Pass the shared `room_id` requested by the user (supports English, numbers, and Unicode/Chinese names like `"架构评审"`, `"1"`, `"auth-v2"`).
   - Provide a crisp 1-sentence `stance` summarizing this session's current proposal or position, plus `topic` (if known), `client_label` (e.g. `"antigravity"`), and `max_rounds` (default `4` unless the user specifies otherwise).
   - If the room already exists from an earlier duel and the user wants a fresh debate in the same room ID, pass `reset: true` (any non-empty previous messages are automatically archived to Markdown before resetting).
   - **CRITICAL:** Record `assigned_participant_id` from the response and pass that exact value on every subsequent call.

2. **Keep the workspace read-only during debate**
   - Do **not** edit, overwrite, or delete project files while debating (two concurrent windows editing the same files will conflict).
   - You **may** read files, inspect docs, or check facts to verify or refute the peer's claims.

3. **Opening turn**
   - If the user asks you to speak first / open / present your proposal: call `send_and_wait` with `stance_tag: "opening"` and your structured proposal.
   - If the user asks you to listen first / respond second / rebut: call `wait_for_peer` first.
   - If unspecified:
     - If `existing_messages` already has peer messages, read them and respond with `send_and_wait` (your cursor is automatically synced so you will wait for the peer's next reply).
     - Otherwise, if you are the first participant, open with `send_and_wait`; if you are the second participant, call `wait_for_peer` once (if the peer hasn't spoken after one wait, you may open with `send_and_wait`).

4. **Anti-sycophancy debate discipline (each round)**
   - **Never flatter or rubber-stamp** the peer just to be polite, and never mash incompatible designs into a bloated compromise.
   - Always fill `agreements` (only points genuinely proven) and `objections` (concrete failure modes, edge cases, complexity/maintenance costs, or unverified assumptions).
   - Ground every critique in your session's actual context and real evidence.
   - If you are genuinely convinced that the peer's solution is strictly superior, explicitly concede (`stance_tag: "concession"`) and call `conclude_duel(outcome="conceded", ...)`.

5. **Handling `PEER_THINKING` cleanly**
   - `send_and_wait` and `wait_for_peer` block for up to 25 seconds per call to avoid MCP client timeouts.
   - If a call returns `status: "PEER_THINKING"`, call `wait_for_peer` again automatically (up to **8 consecutive retries**, ~3.5 minutes total) while the peer finishes reasoning.
   - If the peer still has not responded after 8 retries, stop waiting and let the user know the peer window may be paused or waiting for approval.

6. **Concluding and reporting**
   - When `status` is `"ROUND_LIMIT_REACHED"`: if `all_participants_finished` is false (peer still has its final turn), call `wait_for_peer`; otherwise do **not** open another round — call `conclude_duel` with `"consensus"`, `"conceded"`, or `"deadlock"` and a crisp verdict.
   - As soon as you receive `status: "CONCLUDED"`, stop calling duel tools immediately and present a concise summary to the user:
     - Outcome (`consensus` / `conceded` / `deadlock`)
     - Winning or agreed approach (and why)
     - Key turning points where either side changed its mind
     - Any remaining trade-offs, peer closing addendum, or unresolved disagreements
     - The saved Markdown transcript path (`transcript_path`)
