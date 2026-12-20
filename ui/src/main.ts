import {
  App,
  applyDocumentTheme,
  applyHostFonts,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import { renderSafeMarkdown } from "./markdown";

interface LocaleOption {
  code: string;
  label: string;
}

interface ParticipantInfo {
  participant_id: string;
  client_label?: string;
  model_label?: string;
  stance?: string;
  turns_used?: number;
  avg_turn_seconds?: number | null;
  live_state?: string;
}

interface MessageInfo {
  seq: number;
  sender: string;
  round: number;
  stance_tag: string;
  content: string;
  agreements?: string[];
  objections?: string[];
  created_at: string;
}

interface AddendumInfo {
  participant_id: string;
  outcome: string;
  verdict: string;
  recorded_at: string;
}

interface RoomSummary {
  room_id: string;
  topic: string;
  status: string;
  message_count: number;
  revision?: number;
}

interface RoomMeta {
  room_id: string;
  topic: string;
  status: string;
  current_round: number;
  max_rounds: number;
  total_messages: number;
  concluded_by?: string | null;
  outcome?: string | null;
  verdict?: string | null;
  transcript_path?: string | null;
  revision?: number;
}

interface OverviewSnapshot {
  room: RoomMeta | null;
  rooms: RoomSummary[];
  participants: ParticipantInfo[];
  messages: MessageInfo[];
  addenda: AddendumInfo[];
  markdown: string;
  truncated: boolean;
  resolved_locale: string;
  available_locales: LocaleOption[];
  ui_strings: Record<string, string>;
  server_time: string;
}

interface FatalErrorState {
  status: number;
  message: string;
}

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
  copy_arbiter_prompt: "Copy Arbiter Prompt",
  copied: "Copied!",
  arbiter_copied: "Arbiter prompt copied!",
  copy_failed: "Copy failed — please copy manually.",
  refresh: "Refresh",
  retry: "Retry",
  room_not_found_title: "Room not found",
  invalid_request_title: "Invalid request",
  arbiter_intro: "Two AI sessions debated the topic below and reached a point that needs an independent third-party ruling. Please evaluate both positions objectively and recommend a clear decision with concrete reasoning.",
  arbiter_meta_heading: "Debate Context",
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
};

const SIDE_ACCENTS = ["var(--side-a)", "var(--side-b)", "var(--side-c)", "var(--side-d)"];

let mode: "mcp" | "http" = "http";
let mcpApp: App | null = null;
let selectedRoomId: string | null = null;
let manualLocale: string | null = null;
let hostLocale: string = navigator.language || "en";
let latestSnapshot: OverviewSnapshot | null = null;
let lastRenderedKey = "";
let lastMessageSeq = 0;
let userPausedAutoScroll = false;
let pollTimer: number | null = null;
let pollInFlight = false;
let connectionError = false;
let fatalError: FatalErrorState | null = null;
let cachedMarkdown: { key: string; text: string } | null = null;

const elRoot = document.getElementById("root")!;

function str(key: string): string {
  return latestSnapshot?.ui_strings?.[key] ?? FALLBACK_STRINGS[key] ?? key;
}

function formatRound(roundNum: number): string {
  const locale = latestSnapshot?.resolved_locale ?? "en";
  if (locale === "zh") {
    return `${str("round")} ${roundNum} ${latestSnapshot?.ui_strings?.round_suffix ?? "轮"}`;
  }
  return `${str("round")} ${roundNum}`;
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
    // Fallback for sandboxed iframes or post-await clipboard activation limits.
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

function truncateExcerpt(text: string, limit: number): string {
  const cleaned = (text || "").trim();
  if (cleaned.length <= limit) return cleaned;
  return `${cleaned.slice(0, limit).trimEnd()}...`;
}

function buildArbiterPrompt(snap: OverviewSnapshot): string {
  const room = snap.room;
  if (!room) return "";

  const lines: string[] = [
    str("arbiter_intro"),
    "",
    `## ${str("arbiter_meta_heading")}`,
    `- Room: \`${room.room_id}\``,
    `- ${str("topic")}: ${room.topic || str("unspecified")}`,
    `- Status: ${str(`status_${room.status}`)}${room.outcome ? ` · ${str(`outcome_${room.outcome}`)}` : ""}`,
    `- Progress: ${formatRound(room.current_round)} / ${room.max_rounds}`,
    "",
    `## ${str("arbiter_participants_heading")}`,
  ];

  for (const p of snap.participants) {
    const meta = [p.client_label, p.model_label].filter(Boolean).join(" · ");
    const tag = meta ? ` (${meta})` : "";
    const stance = p.stance ? ` — ${p.stance}` : "";
    lines.push(`- **${p.participant_id}**${tag}${stance}`);
  }

  if (room.verdict || snap.addenda.length > 0) {
    lines.push("", `## ${str("arbiter_verdict_heading")}`);
    if (room.verdict) {
      lines.push(`- **${room.concluded_by || "-"}**: ${truncateExcerpt(room.verdict, 800)}`);
    }
    for (const ad of snap.addenda) {
      lines.push(`- **${ad.participant_id}** (${ad.outcome}): ${truncateExcerpt(ad.verdict, 600)}`);
    }
  }

  const seenObj = new Set<string>();
  const objections: string[] = [];
  for (let i = snap.messages.length - 1; i >= 0 && objections.length < 12; i -= 1) {
    const msg = snap.messages[i];
    if (!msg.objections) continue;
    for (const obj of msg.objections) {
      const normalized = obj.trim();
      if (!normalized || seenObj.has(normalized)) continue;
      seenObj.add(normalized);
      objections.push(`- [#${msg.seq} · ${msg.sender}] ${normalized}`);
      if (objections.length >= 12) break;
    }
  }
  if (objections.length > 0) {
    lines.push("", `## ${str("arbiter_objections_heading")}`, ...objections);
  }

  const recent = snap.messages.slice(-4);
  if (recent.length > 0) {
    lines.push("", `## ${str("arbiter_recent_heading")}`);
    for (const msg of recent) {
      lines.push(`### #${msg.seq} · ${formatRound(msg.round)} · ${msg.sender} (${msg.stance_tag})`);
      lines.push(truncateExcerpt(msg.content, 600), "");
    }
  }

  lines.push(str("arbiter_ask"));
  return lines.join("\n").trim();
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
    addendaCount: snap.addenda.length,
    truncated: snap.truncated,
    locale: snap.resolved_locale,
    err: connectionError,
    fatal: fatalError,
  });
}

function createCopyMarkdownButton(snap: OverviewSnapshot): HTMLButtonElement {
  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "btn";
  copyBtn.textContent = str("copy_markdown");
  copyBtn.addEventListener("click", () => {
    if (!latestSnapshot?.room) return;
    const restore = copyBtn.textContent || str("copy_markdown");
    copyBtn.disabled = true;
    void fetchFullMarkdown(latestSnapshot)
      .then((md) => {
        if (!md) {
          flashButtonLabel(copyBtn, str("copy_failed"), restore);
          return;
        }
        return copyTextWithFeedback(md, copyBtn, str("copied"));
      })
      .catch(() => {
        flashButtonLabel(copyBtn, str("copy_failed"), restore);
      })
      .finally(() => {
        copyBtn.disabled = false;
      });
  });
  return copyBtn;
}

function createArbiterButton(snap: OverviewSnapshot, highlight: boolean): HTMLButtonElement {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = highlight ? "btn btn-accent" : "btn";
  btn.textContent = str("copy_arbiter_prompt");
  btn.addEventListener("click", () => {
    if (!latestSnapshot?.room) return;
    const prompt = buildArbiterPrompt(latestSnapshot);
    if (prompt) {
      void copyTextWithFeedback(prompt, btn, str("arbiter_copied"));
    }
  });
  return btn;
}

function render(snap: OverviewSnapshot | null): void {
  latestSnapshot = snap;
  const nextKey = snap ? buildRenderKey(snap) : `empty:${connectionError}:${JSON.stringify(fatalError)}`;
  if (nextKey === lastRenderedKey) return;
  lastRenderedKey = nextKey;

  const prevSeq = lastMessageSeq;
  const newMaxSeq = snap?.messages?.length ? snap.messages[snap.messages.length - 1].seq : 0;
  const hasNewMessages = newMaxSeq > prevSeq;
  lastMessageSeq = newMaxSeq;

  const wasNearBottom = isNearBottom();

  const shell = document.createElement("div");
  shell.className = "app-shell";

  // 1. Sticky Top Header
  const topbar = document.createElement("header");
  topbar.className = "topbar";

  const row1 = document.createElement("div");
  row1.className = "topbar-row";

  const brand = document.createElement("div");
  brand.className = "brand";
  const titleSpan = document.createElement("span");
  titleSpan.textContent = str("app_title");
  brand.appendChild(titleSpan);

  if (snap?.room && !fatalError) {
    const pill = document.createElement("span");
    const isLive = snap.room.status === "active" || snap.room.status === "open";
    pill.className = `status-pill ${isLive ? "is-live" : ""}`;
    const dot = document.createElement("span");
    dot.className = "pulse-dot";
    pill.appendChild(dot);
    const lbl = document.createElement("span");
    lbl.textContent = str(`status_${snap.room.status}`);
    pill.appendChild(lbl);
    brand.appendChild(pill);
  }
  row1.appendChild(brand);

  const controls = document.createElement("div");
  controls.className = "controls";

  // Room switcher
  if (snap && snap.rooms.length > 0) {
    const roomSelect = document.createElement("select");
    roomSelect.setAttribute("aria-label", str("select_room"));
    for (const r of snap.rooms) {
      const opt = document.createElement("option");
      opt.value = r.room_id;
      const dotChar = r.status === "concluded" ? "✓" : "●";
      opt.textContent = `${dotChar} ${r.room_id} (${r.message_count})`;
      if (snap.room && r.room_id === snap.room.room_id && !fatalError) opt.selected = true;
      roomSelect.appendChild(opt);
    }
    roomSelect.addEventListener("change", () => {
      selectedRoomId = roomSelect.value;
      lastMessageSeq = 0;
      userPausedAutoScroll = false;
      fatalError = null;
      cachedMarkdown = null;
      void fetchOnce(true);
    });
    controls.appendChild(roomSelect);
  }

  // Language switcher
  const locales = snap?.available_locales ?? [
    { code: "en", label: "English" },
    { code: "zh", label: "简体中文" },
    { code: "fr", label: "Français" },
  ];
  const langSelect = document.createElement("select");
  langSelect.setAttribute("aria-label", str("language"));
  const curLocale = manualLocale ?? snap?.resolved_locale ?? "en";
  for (const loc of locales) {
    const opt = document.createElement("option");
    opt.value = loc.code;
    opt.textContent = loc.label;
    if (loc.code === curLocale) opt.selected = true;
    langSelect.appendChild(opt);
  }
  langSelect.addEventListener("change", () => {
    manualLocale = langSelect.value;
    cachedMarkdown = null;
    fatalError = null;
    void fetchOnce(true);
  });
  controls.appendChild(langSelect);

  // Action buttons (on-demand markdown copy + arbiter prompt)
  if (snap?.room && !fatalError && (snap.messages.length > 0 || snap.markdown)) {
    const needsArbiter =
      snap.room.status === "concluded" &&
      (snap.room.outcome === "deadlock" || snap.room.outcome === "max_rounds");
    if (snap.messages.length >= 2 && snap.room.status !== "concluded") {
      controls.appendChild(createArbiterButton(snap, false));
    } else if (snap.room.status === "concluded" && !snap.room.verdict && needsArbiter) {
      controls.appendChild(createArbiterButton(snap, true));
    }
    controls.appendChild(createCopyMarkdownButton(snap));
  }

  row1.appendChild(controls);
  topbar.appendChild(row1);

  if (snap?.room && !fatalError) {
    const row2 = document.createElement("div");
    row2.className = "progress-row";

    const topicEl = document.createElement("div");
    topicEl.className = "topic-text";
    topicEl.textContent = snap.room.topic || `${snap.room.room_id}`;
    topicEl.title = snap.room.topic || snap.room.room_id;
    row2.appendChild(topicEl);

    const barWrap = document.createElement("div");
    barWrap.className = "round-bar-wrap";
    const rText = document.createElement("span");
    rText.textContent = `${formatRound(snap.room.current_round)} / ${snap.room.max_rounds}`;
    barWrap.appendChild(rText);

    const bar = document.createElement("div");
    bar.className = "round-bar";
    const fill = document.createElement("div");
    fill.className = "round-bar-fill";
    const pct = Math.min(100, Math.round((snap.room.current_round / Math.max(1, snap.room.max_rounds)) * 100));
    fill.style.width = `${pct}%`;
    bar.appendChild(fill);
    barWrap.appendChild(bar);
    row2.appendChild(barWrap);

    topbar.appendChild(row2);
  }

  shell.appendChild(topbar);

  // 2. Main Body
  const main = document.createElement("main");
  main.className = "content";

  if (fatalError) {
    const box = document.createElement("div");
    box.className = "empty-state error-state";
    const h2 = document.createElement("h2");
    h2.textContent = fatalError.status === 404 ? str("room_not_found_title") : str("invalid_request_title");
    const p = document.createElement("p");
    p.textContent = fatalError.message;
    const retryBtn = document.createElement("button");
    retryBtn.type = "button";
    retryBtn.className = "btn";
    retryBtn.textContent = str("retry");
    retryBtn.addEventListener("click", () => {
      fatalError = null;
      void fetchOnce(true);
    });
    box.appendChild(h2);
    box.appendChild(p);
    box.appendChild(retryBtn);
    main.appendChild(box);
  } else {
    if (connectionError) {
      const errBanner = document.createElement("div");
      errBanner.className = "notice-banner";
      errBanner.textContent = str("connection_error");
      main.appendChild(errBanner);
    }

    if (!snap || !snap.room) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      const h2 = document.createElement("h2");
      h2.textContent = str("no_rooms_title");
      const p = document.createElement("p");
      p.textContent = str("no_rooms_hint");
      empty.appendChild(h2);
      empty.appendChild(p);
      main.appendChild(empty);
    } else {
      if (snap.truncated) {
        const trunc = document.createElement("div");
        trunc.className = "notice-banner";
        trunc.textContent = str("truncated_notice");
        main.appendChild(trunc);
      }

      // Accent map per participant
      const accentBySender = new Map<string, string>();
      snap.participants.forEach((p, idx) => {
        accentBySender.set(p.participant_id, SIDE_ACCENTS[idx % SIDE_ACCENTS.length]);
      });

      // Participant Versus Grid
      if (snap.participants.length > 0) {
        const arena = document.createElement("section");
        arena.className = "arena-grid";
        arena.setAttribute("aria-label", str("participants"));

        for (const p of snap.participants) {
          const card = document.createElement("div");
          card.className = "fighter-card";
          card.style.setProperty("--accent", accentBySender.get(p.participant_id) ?? SIDE_ACCENTS[0]);

          const head = document.createElement("div");
          head.className = "fighter-head";
          const name = document.createElement("div");
          name.className = "fighter-name";
          name.textContent = p.participant_id;
          head.appendChild(name);

          const st = document.createElement("span");
          const ls = p.live_state || "waiting";
          st.className = `fighter-state state-${ls}`;
          st.textContent = str(`peer_${ls}`);
          head.appendChild(st);
          card.appendChild(head);

          const meta = document.createElement("div");
          meta.className = "fighter-meta";
          const badgeParts = [p.client_label, p.model_label].filter(Boolean);
          if (badgeParts.length > 0) {
            const chip = document.createElement("span");
            chip.className = "meta-chip";
            chip.textContent = badgeParts.join(" · ");
            meta.appendChild(chip);
          }
          const turnsChip = document.createElement("span");
          turnsChip.className = "meta-chip";
          turnsChip.textContent = `${p.turns_used ?? 0}/${snap.room.max_rounds} ${str("turns_unit")}`;
          meta.appendChild(turnsChip);

          if (typeof p.avg_turn_seconds === "number") {
            const avgChip = document.createElement("span");
            avgChip.className = "meta-chip";
            avgChip.textContent = `${str("avg_turn_prefix")} ${Math.round(p.avg_turn_seconds)}${str("sec_suffix")}`;
            meta.appendChild(avgChip);
          }
          card.appendChild(meta);

          if (p.stance) {
            const stanceP = document.createElement("p");
            stanceP.className = "fighter-stance";
            stanceP.textContent = p.stance;
            card.appendChild(stanceP);
          }
          arena.appendChild(card);
        }
        main.appendChild(arena);
      }

      // Pinned Final Verdict Card
      if (snap.room.status === "concluded" && snap.room.verdict) {
        const vc = document.createElement("section");
        vc.className = "verdict-card";

        const vh = document.createElement("div");
        vh.className = "verdict-header";
        const vt = document.createElement("div");
        vt.className = "verdict-title";
        const outcomeLabel = snap.room.outcome ? str(`outcome_${snap.room.outcome}`) : "";
        vt.textContent = outcomeLabel ? `${str("final_verdict")} · ${outcomeLabel}` : str("final_verdict");
        vh.appendChild(vt);

        const actions = document.createElement("div");
        actions.className = "verdict-actions";
        const vs = document.createElement("div");
        vs.className = "verdict-sub";
        vs.textContent = `${str("concluded_by")}: ${snap.room.concluded_by || "-"}`;
        actions.appendChild(vs);

        const highlightArbiter = snap.room.outcome === "deadlock" || snap.room.outcome === "max_rounds";
        actions.appendChild(createArbiterButton(snap, highlightArbiter));
        vh.appendChild(actions);
        vc.appendChild(vh);

        const vBody = document.createElement("div");
        vBody.className = "md-body";
        vBody.appendChild(renderSafeMarkdown(snap.room.verdict, openExternalLink));
        vc.appendChild(vBody);

        if (snap.addenda && snap.addenda.length > 0) {
          for (const ad of snap.addenda) {
            const ac = document.createElement("div");
            ac.className = "addendum-card";
            const at = document.createElement("div");
            at.className = "verdict-sub";
            at.textContent = `${str("peer_addendum")} · ${ad.participant_id} (${str(`outcome_${ad.outcome}`)})`;
            ac.appendChild(at);
            const ab = document.createElement("div");
            ab.className = "md-body";
            ab.appendChild(renderSafeMarkdown(ad.verdict, openExternalLink));
            ac.appendChild(ab);
            vc.appendChild(ac);
          }
        }

        if (snap.room.transcript_path) {
          const tp = document.createElement("div");
          tp.className = "transcript-path";
          tp.textContent = `${str("transcript_saved")}: ${snap.room.transcript_path}`;
          vc.appendChild(tp);
        }

        main.appendChild(vc);
      }

      // Debate Timeline
      const logTitle = document.createElement("div");
      logTitle.className = "section-label";
      logTitle.textContent = `${str("debate_log")} (${snap.messages.length})`;
      main.appendChild(logTitle);

      const timeline = document.createElement("section");
      timeline.className = "timeline";
      timeline.setAttribute("aria-live", "polite");

      if (snap.messages.length === 0) {
        const waitBox = document.createElement("div");
        waitBox.className = "empty-state";
        waitBox.textContent = str("no_messages_yet");
        timeline.appendChild(waitBox);
      } else {
        for (const msg of snap.messages) {
          const card = document.createElement("article");
          card.className = "msg-card";
          card.style.setProperty("--accent", accentBySender.get(msg.sender) ?? SIDE_ACCENTS[0]);

          const head = document.createElement("div");
          head.className = "msg-head";

          const who = document.createElement("div");
          who.className = "msg-who";

          const seqEl = document.createElement("span");
          seqEl.className = "msg-seq";
          seqEl.textContent = `#${msg.seq}`;
          who.appendChild(seqEl);

          const senderEl = document.createElement("span");
          senderEl.className = "msg-sender";
          senderEl.textContent = msg.sender;
          who.appendChild(senderEl);

          const roundBadge = document.createElement("span");
          roundBadge.className = "badge";
          roundBadge.textContent = formatRound(msg.round);
          who.appendChild(roundBadge);

          const stanceBadge = document.createElement("span");
          stanceBadge.className = "badge";
          stanceBadge.textContent = str(`stance_${msg.stance_tag}`);
          who.appendChild(stanceBadge);

          head.appendChild(who);

          const timeEl = document.createElement("time");
          timeEl.className = "msg-time";
          timeEl.textContent = msg.created_at.replace("T", " ").replace("Z", " UTC");
          head.appendChild(timeEl);

          card.appendChild(head);

          const body = document.createElement("div");
          body.className = "md-body";
          body.appendChild(renderSafeMarkdown(msg.content, openExternalLink));
          card.appendChild(body);

          const hasAgreements = Boolean(msg.agreements && msg.agreements.length > 0);
          const hasObjections = Boolean(msg.objections && msg.objections.length > 0);
          if (hasAgreements || hasObjections) {
            const pGrid = document.createElement("div");
            pGrid.className = "points-grid";

            if (hasAgreements) {
              const okBox = document.createElement("div");
              okBox.className = "points-box ok";
              const pt = document.createElement("div");
              pt.className = "points-title";
              pt.textContent = `✓ ${str("accepted_points")}`;
              okBox.appendChild(pt);
              const ul = document.createElement("ul");
              for (const item of msg.agreements!) {
                const li = document.createElement("li");
                li.textContent = item;
                ul.appendChild(li);
              }
              okBox.appendChild(ul);
              pGrid.appendChild(okBox);
            }

            if (hasObjections) {
              const wBox = document.createElement("div");
              wBox.className = "points-box warn";
              const pt = document.createElement("div");
              pt.className = "points-title";
              pt.textContent = `! ${str("unresolved_objections")}`;
              wBox.appendChild(pt);
              const ul = document.createElement("ul");
              for (const item of msg.objections!) {
                const li = document.createElement("li");
                li.textContent = item;
                ul.appendChild(li);
              }
              wBox.appendChild(ul);
              pGrid.appendChild(wBox);
            }

            card.appendChild(pGrid);
          }

          timeline.appendChild(card);
        }
      }
      main.appendChild(timeline);
    }
  }

  shell.appendChild(main);

  // Jump-to-latest pill
  const jumpBtn = document.createElement("button");
  jumpBtn.id = "jump-pill";
  jumpBtn.type = "button";
  jumpBtn.className = `jump-pill ${fatalError || !userPausedAutoScroll || !snap?.messages?.length ? "hidden" : ""}`;
  jumpBtn.textContent = `↓ ${str("jump_to_latest")}`;
  jumpBtn.addEventListener("click", () => {
    userPausedAutoScroll = false;
    scrollToBottom();
    jumpBtn.classList.add("hidden");
  });
  shell.appendChild(jumpBtn);

  elRoot.replaceChildren(shell);

  if (!fatalError && hasNewMessages && !userPausedAutoScroll && wasNearBottom) {
    window.requestAnimationFrame(scrollToBottom);
  }
}

function nextPollDelayMs(): number {
  if (document.hidden) return 5000;
  if (latestSnapshot?.room?.status === "concluded") return 5000;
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
  // Parse query params for standalone HTTP watch mode.
  const qs = new URLSearchParams(window.location.search);
  if (qs.get("room")) selectedRoomId = qs.get("room");
  if (qs.get("lang")) manualLocale = qs.get("lang");

  const inIframe = window.parent !== window;
  if (inIframe) {
    const app = new App({ name: "Chat Duel Overview", version: "1.3.0" }, {});

    // Register handlers BEFORE connect() per MCP Apps spec.
    app.ontoolinput = ({ arguments: args }: any) => {
      if (args && typeof args.room_id === "string" && args.room_id.trim()) {
        selectedRoomId = args.room_id.trim();
      }
      if (args && typeof args.locale === "string" && args.locale.trim()) {
        manualLocale = args.locale.trim();
      }
    };
    app.ontoolresult = (result: any) => {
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
