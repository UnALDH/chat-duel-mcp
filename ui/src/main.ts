import {
  App,
  applyDocumentTheme,
  applyHostFonts,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import { renderOverviewShell } from "./render";
import type { FatalErrorState, OverviewSnapshot } from "./types";

const FALLBACK_STRINGS: Record<string, string> = {
  app_title: "Chat Duel",
  topic: "Topic",
  unspecified: "(unspecified)",
  participants: "Participants",
  final_verdict: "Final Verdict",
  concluded_by: "Concluded by",
  peer_addendum: "Peer Closing Addendum",
  debate_log: "Debate Log",
  accepted_points: "Accepted points",
  unresolved_objections: "Unresolved objections",
  round: "Round",
  status_open: "Open",
  status_active: "Live",
  status_concluded: "Concluded",
  copy_markdown: "Copy Markdown",
  download_markdown: "Download .md",
  copy_arbiter_prompt: "Copy Arbiter Prompt",
  copied: "Copied!",
  arbiter_copied: "Arbiter prompt copied!",
  copy_failed: "Copy failed — please copy manually.",
  refresh: "Refresh",
  retry: "Retry",
  room_not_found_title: "Room not found",
  invalid_request_title: "Invalid request",
  arbiter_intro: "Two AI sessions debated the topic below and reached a point that needs an independent third-party ruling.",
  arbiter_meta_heading: "Debate Context",
  arbiter_room_label: "Room",
  arbiter_status_label: "Status",
  arbiter_progress_label: "Progress",
  arbiter_participants_heading: "Participants & Stances",
  arbiter_verdict_heading: "Latest Verdict / Status",
  arbiter_objections_heading: "Key Unresolved Objections",
  arbiter_recent_heading: "Recent Exchanges",
  arbiter_ask: "Your task: (1) Identify the strongest point on each side; (2) Call out weak assumptions or unverified claims; (3) Give a concrete, actionable final recommendation.",
  no_rooms_title: "No active duel rooms yet",
  no_rooms_hint: "Ask two AI chat windows to join the same room with chat-duel MCP.",
  no_messages_yet: "Waiting for the opening argument...",
  jump_to_latest: "Jump to latest",
  truncated_notice: "Earlier messages were truncated for live preview.",
  transcript_saved: "Transcript file",
  connection_error: "Reconnecting...",
  turns_unit: "turns",
  avg_turn_prefix: "avg",
  sec_suffix: "s/turn",
  peer_blind_waiting: "Blind opening",
  peer_sealed: "Sealed",
  blind_opening_label: "Blind Opening",
  blind_sealed_notice: "Sealed Round 1 opening — hidden until both sides submit.",
  ledger_title: "Consensus vs. Open Objections",
  ledger_consensus_tab: "Accepted / Resolved",
  ledger_unresolved_tab: "Open Objections",
  ledger_empty_consensus: "No agreed or resolved points yet.",
  ledger_empty_unresolved: "No open objections.",
  obj_status_addressed: "Addressed",
  obj_status_conceded: "Conceded",
  obj_status_unresolved: "Unresolved",
  changed_mind_label: "Reason for changing mind",
};

let mode: "mcp" | "http" = "http";
let mcpApp: App | null = null;
let selectedRoomId: string | null = null;
let manualLocale: string | null = null;
let hostLocale: string = navigator.language || "en";
let latestSnapshot: OverviewSnapshot | null = null;
let lastRenderedKey = "";
let lastMessageSeq = 0;
let userPausedAutoScroll = false;
let ledgerExpanded = true;
let pollTimer: number | null = null;
let pollInFlight = false;
let connectionError = false;
let fatalError: FatalErrorState | null = null;
let cachedMarkdown: { key: string; text: string } | null = null;

const elRoot = document.getElementById("root")!;

function str(key: string): string {
  return latestSnapshot?.ui_strings?.[key] ?? FALLBACK_STRINGS[key] ?? key;
}

function isNearBottom(): boolean {
  const doc = document.documentElement;
  return doc.scrollHeight - (window.scrollY + window.innerHeight) < 100;
}

function scrollToBottom(): void {
  window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "smooth" });
}

window.addEventListener(
  "scroll",
  () => {
    const near = isNearBottom();
    userPausedAutoScroll = !near;
    const pill = document.getElementById("jump-pill");
    if (pill) {
      pill.classList.toggle("hidden", near || !latestSnapshot?.messages?.length);
    }
  },
  { passive: true },
);

function openExternalLink(url: string): void {
  if (mode === "mcp" && mcpApp) {
    const caps = mcpApp.getHostCapabilities();
    if (caps?.openLinks) {
      void mcpApp.openLink({ url });
      return;
    }
  }
  window.open(url, "_blank", "noopener,noreferrer");
}

function flashButtonLabel(btn: HTMLButtonElement, label: string, restoreText: string): void {
  btn.textContent = label;
  window.setTimeout(() => {
    btn.textContent = restoreText;
  }, 1600);
}

async function copyTextWithFeedback(
  text: string,
  btn: HTMLButtonElement,
  successLabel: string,
): Promise<void> {
  const restore = btn.textContent || "";
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      throw new Error("clipboard unavailable");
    }
    flashButtonLabel(btn, successLabel, restore);
    return;
  } catch {
    // Fallback for sandboxed iframes or post-await activation limits.
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    flashButtonLabel(btn, ok ? successLabel : str("copy_failed"), restore);
  } catch {
    flashButtonLabel(btn, str("copy_failed"), restore);
  }
}

function markdownCacheKey(snap: OverviewSnapshot): string {
  const room = snap.room;
  return `${room?.room_id ?? ""}:${room?.revision ?? 0}:${snap.resolved_locale}:${snap.messages.length}:${snap.addenda.length}`;
}

async function fetchFullMarkdown(snap: OverviewSnapshot): Promise<string> {
  const key = markdownCacheKey(snap);
  if (snap.markdown) {
    cachedMarkdown = { key, text: snap.markdown };
    return snap.markdown;
  }
  if (cachedMarkdown && cachedMarkdown.key === key) {
    return cachedMarkdown.text;
  }
  const roomId = snap.room?.room_id;
  if (!roomId) return "";

  let text = "";
  if (mode === "mcp" && mcpApp) {
    const args: Record<string, string | boolean> = {
      room_id: roomId,
      include_markdown: true,
    };
    if (manualLocale) args.locale = manualLocale;
    if (hostLocale) args.host_locale = hostLocale;
    const res = await mcpApp.callServerTool({
      name: "duel_overview",
      arguments: args,
    });
    if (res?.isError) {
      throw new Error("tool error");
    }
    const full = res?.structuredContent as unknown as OverviewSnapshot | undefined;
    text = full?.markdown ?? "";
  } else {
    const params = new URLSearchParams({ room_id: roomId });
    if (manualLocale) params.set("locale", manualLocale);
    if (hostLocale) params.set("host_locale", hostLocale);
    const resp = await fetch(`/api/transcript?${params.toString()}`, { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    text = await resp.text();
  }
  if (text) {
    cachedMarkdown = { key, text };
  }
  return text;
}

function extractMcpToolError(res: any): string {
  const textPart = res?.content?.find((c: any) => c?.type === "text" && typeof c?.text === "string")?.text;
  if (textPart) {
    try {
      const parsed = JSON.parse(textPart) as { error?: string };
      if (parsed?.error) return parsed.error;
    } catch {
      return textPart;
    }
  }
  return "Room request failed.";
}

function downloadTranscript(roomId: string): void {
  const params = new URLSearchParams({ room_id: roomId, download: "1" });
  if (manualLocale) params.set("locale", manualLocale);
  if (hostLocale) params.set("host_locale", hostLocale);
  const a = document.createElement("a");
  a.href = `/api/transcript?${params.toString()}`;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
}

function buildRenderKey(snap: OverviewSnapshot): string {
  return JSON.stringify({
    room: snap.room,
    rooms: snap.rooms.map((r) => `${r.room_id}:${r.status}:${r.message_count}:${r.revision ?? 0}`),
    participants: snap.participants.map(
      (p) => `${p.participant_id}:${p.model_label}:${p.live_state}:${p.turns_used}:${p.avg_turn_seconds}`,
    ),
    msgCount: snap.messages.length,
    lastSeq: snap.messages.length ? snap.messages[snap.messages.length - 1].seq : 0,
    sealedCount: snap.messages.filter((m) => m.sealed).length,
    addendaCount: snap.addenda.length,
    unresolvedCount: snap.ledger?.unresolved?.length ?? 0,
    resolvedCount: (snap.ledger?.resolved?.length ?? 0) + (snap.ledger?.agreements?.length ?? 0),
    truncated: snap.truncated,
    locale: snap.resolved_locale,
    err: connectionError,
    fatal: fatalError,
    ledgerExpanded,
  });
}

function render(snap: OverviewSnapshot | null): void {
  latestSnapshot = snap;
  const nextKey = snap
    ? buildRenderKey(snap)
    : `empty:${connectionError}:${JSON.stringify(fatalError)}:${ledgerExpanded}`;
  if (nextKey === lastRenderedKey) return;
  lastRenderedKey = nextKey;

  const prevSeq = lastMessageSeq;
  const newMaxSeq = snap?.messages?.length ? snap.messages[snap.messages.length - 1].seq : 0;
  const hasNewMessages = newMaxSeq > prevSeq;
  lastMessageSeq = newMaxSeq;

  const wasNearBottom = isNearBottom();

  const shell = renderOverviewShell(
    snap,
    {
      connectionError,
      fatalError,
      manualLocale,
      userPausedAutoScroll,
      ledgerExpanded,
      onToggleLedger: (open) => {
        ledgerExpanded = open;
        // Keep lastRenderedKey aligned with user toggle so the next 1.5s poll does not rebuild the DOM.
        lastRenderedKey = latestSnapshot
          ? buildRenderKey(latestSnapshot)
          : `empty:${connectionError}:${JSON.stringify(fatalError)}:${ledgerExpanded}`;
      },
    },
    {
      mode,
      str,
      onSelectRoom: (roomId) => {
        selectedRoomId = roomId;
        lastMessageSeq = 0;
        userPausedAutoScroll = false;
        fatalError = null;
        cachedMarkdown = null;
        void fetchOnce(true);
      },
      onSelectLocale: (locale) => {
        manualLocale = locale;
        cachedMarkdown = null;
        fatalError = null;
        void fetchOnce(true);
      },
      onRetry: () => {
        fatalError = null;
        void fetchOnce(true);
      },
      onCopyMarkdown: (btn) => {
        if (!latestSnapshot?.room) return;
        const restore = btn.textContent || str("copy_markdown");
        btn.disabled = true;
        void fetchFullMarkdown(latestSnapshot)
          .then((md) => {
            if (!md) {
              flashButtonLabel(btn, str("copy_failed"), restore);
              return;
            }
            return copyTextWithFeedback(md, btn, str("copied"));
          })
          .catch(() => {
            flashButtonLabel(btn, str("copy_failed"), restore);
          })
          .finally(() => {
            btn.disabled = false;
          });
      },
      onCopyArbiter: (prompt, btn) => {
        if (prompt) {
          void copyTextWithFeedback(prompt, btn, str("arbiter_copied"));
        }
      },
      onDownloadMarkdown: downloadTranscript,
      onJumpToLatest: (btn) => {
        userPausedAutoScroll = false;
        scrollToBottom();
        btn.classList.add("hidden");
      },
      onOpenLink: openExternalLink,
    },
  );

  elRoot.replaceChildren(shell);

  if (!fatalError && hasNewMessages && !userPausedAutoScroll && wasNearBottom) {
    window.requestAnimationFrame(scrollToBottom);
  }
}

function nextPollDelayMs(): number {
  if (document.hidden) return 5000;
  if (latestSnapshot?.room?.status === "concluded") return 5000;
  // Slightly gentler polling when embedded in compact inline chat cards (e.g. Cursor / VS Code).
  if (mode === "mcp" && window.innerWidth > 0 && window.innerWidth <= 700) return 2500;
  return 1500;
}

function scheduleNextPoll(): void {
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer);
    pollTimer = null;
  }
  if (fatalError !== null) return;
  pollTimer = window.setTimeout(() => {
    void fetchOnce(false);
  }, nextPollDelayMs());
}

async function fetchOnce(immediate: boolean): Promise<void> {
  if (pollInFlight) {
    if (immediate) scheduleNextPoll();
    return;
  }
  pollInFlight = true;
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer);
    pollTimer = null;
  }

  try {
    let snap: OverviewSnapshot | null = null;
    if (mode === "mcp" && mcpApp) {
      const args: Record<string, string | boolean> = { include_markdown: false };
      if (selectedRoomId) args.room_id = selectedRoomId;
      if (manualLocale) args.locale = manualLocale;
      if (hostLocale) args.host_locale = hostLocale;

      const res = await mcpApp.callServerTool({
        name: "duel_overview",
        arguments: args,
      });
      if (res?.isError) {
        const msg = extractMcpToolError(res);
        const status = /does not exist|not found/i.test(msg) ? 404 : 400;
        fatalError = { status, message: msg };
        connectionError = false;
        render(latestSnapshot);
        return;
      }
      if (res?.structuredContent) {
        snap = res.structuredContent as unknown as OverviewSnapshot;
      }
    } else {
      const params = new URLSearchParams();
      if (selectedRoomId) params.set("room_id", selectedRoomId);
      if (manualLocale) params.set("locale", manualLocale);
      if (hostLocale) params.set("host_locale", hostLocale);
      const resp = await fetch(`/api/overview?${params.toString()}`, { cache: "no-store" });
      if (resp.status === 404 || resp.status === 400) {
        let msg = `HTTP ${resp.status}`;
        try {
          const errBody = (await resp.json()) as { error?: string };
          if (errBody?.error) msg = errBody.error;
        } catch {
          // Ignore malformed error body.
        }
        fatalError = { status: resp.status, message: msg };
        connectionError = false;
        render(latestSnapshot);
        return;
      }
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      snap = (await resp.json()) as OverviewSnapshot;
    }

    fatalError = null;
    connectionError = false;
    if (snap) {
      if (!selectedRoomId && snap.room?.room_id) {
        selectedRoomId = snap.room.room_id;
      }
      render(snap);
    }
  } catch {
    connectionError = true;
    render(latestSnapshot);
  } finally {
    pollInFlight = false;
    scheduleNextPoll();
  }
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && fatalError === null) {
    void fetchOnce(true);
  }
});

function applyHostContext(ctx: Record<string, any> | null | undefined): void {
  if (!ctx) return;
  if (ctx.theme) {
    applyDocumentTheme(ctx.theme);
    document.documentElement.setAttribute("data-theme", String(ctx.theme));
  }
  if (ctx.styles?.variables) {
    applyHostStyleVariables(ctx.styles.variables);
  }
  if (ctx.styles?.css?.fonts) {
    applyHostFonts(ctx.styles.css.fonts);
  }
  if (typeof ctx.locale === "string" && ctx.locale.trim()) {
    hostLocale = ctx.locale.trim();
  }
}

async function boot(): Promise<void> {
  const qs = new URLSearchParams(window.location.search);
  if (qs.get("room")) selectedRoomId = qs.get("room");
  if (qs.get("lang")) manualLocale = qs.get("lang");

  const inIframe = window.parent !== window;
  if (inIframe) {
    const app = new App({ name: "Chat Duel Overview", version: "1.4.1" }, {});

    app.ontoolinput = ({ arguments: args }: any) => {
      if (args && typeof args.room_id === "string" && args.room_id.trim()) {
        selectedRoomId = args.room_id.trim();
      }
      if (args && typeof args.locale === "string" && args.locale.trim()) {
        manualLocale = args.locale.trim();
      }
    };
    app.ontoolresult = (result: any) => {
      if (result?.isError) {
        const msg = extractMcpToolError(result);
        fatalError = { status: /does not exist|not found/i.test(msg) ? 404 : 400, message: msg };
        connectionError = false;
        render(latestSnapshot);
        return;
      }
      if (result?.structuredContent) {
        const snap = result.structuredContent as OverviewSnapshot;
        if (snap.room?.room_id) selectedRoomId = snap.room.room_id;
        fatalError = null;
        connectionError = false;
        render(snap);
      }
    };
    app.onhostcontextchanged = (ctx: any) => {
      applyHostContext(ctx);
      if (latestSnapshot && !manualLocale && fatalError === null) {
        void fetchOnce(true);
      }
    };

    try {
      await Promise.race([
        app.connect(),
        new Promise((_, reject) => window.setTimeout(() => reject(new Error("connect timeout")), 2500)),
      ]);
      mode = "mcp";
      mcpApp = app;
      applyHostContext(app.getHostContext() as any);
      if (!latestSnapshot) {
        await fetchOnce(true);
      } else {
        scheduleNextPoll();
      }
      return;
    } catch {
      // Fallback to standalone HTTP watch mode if not inside an MCP Apps host.
    }
  }

  mode = "http";
  await fetchOnce(true);
}

void boot();
