import { buildArbiterPrompt, formatRoundLabel } from "./arbiter";
import { renderSafeMarkdown, type LinkHandler } from "./markdown";
import type { FatalErrorState, OverviewSnapshot } from "./types";

const SIDE_ACCENTS = ["var(--side-a)", "var(--side-b)", "var(--side-c)", "var(--side-d)"];

export interface RenderCallbacks {
  mode: "mcp" | "http";
  str: (key: string) => string;
  onSelectRoom: (roomId: string) => void;
  onSelectLocale: (locale: string) => void;
  onRetry: () => void;
  onCopyMarkdown: (btn: HTMLButtonElement) => void;
  onCopyArbiter: (prompt: string, btn: HTMLButtonElement) => void;
  onDownloadMarkdown: (roomId: string) => void;
  onJumpToLatest: (btn: HTMLButtonElement) => void;
  onOpenLink: LinkHandler;
}

export function renderOverviewShell(
  snap: OverviewSnapshot | null,
  opts: {
    connectionError: boolean;
    fatalError: FatalErrorState | null;
    manualLocale: string | null;
    userPausedAutoScroll: boolean;
    ledgerExpanded: boolean;
    onToggleLedger: (open: boolean) => void;
  },
  cb: RenderCallbacks,
): HTMLElement {
  const { str } = cb;
  const { connectionError, fatalError, manualLocale, userPausedAutoScroll } = opts;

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

    if (snap.room.blind_opening) {
      const blindBadge = document.createElement("span");
      blindBadge.className = "badge";
      blindBadge.textContent = str("blind_opening_label");
      brand.appendChild(blindBadge);
    }
  }
  row1.appendChild(brand);

  const controls = document.createElement("div");
  controls.className = "controls";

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
    roomSelect.addEventListener("change", () => cb.onSelectRoom(roomSelect.value));
    controls.appendChild(roomSelect);
  }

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
  langSelect.addEventListener("change", () => cb.onSelectLocale(langSelect.value));
  controls.appendChild(langSelect);

  if (snap?.room && !fatalError && (snap.messages.length > 0 || snap.markdown)) {
    const unsealedCount = snap.messages.filter((m) => !m.sealed).length;
    const needsArbiter =
      snap.room.status === "concluded" &&
      (snap.room.outcome === "deadlock" || snap.room.outcome === "max_rounds");
    if (unsealedCount >= 2 && snap.room.status !== "concluded") {
      const arbBtn = document.createElement("button");
      arbBtn.type = "button";
      arbBtn.className = "btn";
      arbBtn.textContent = str("copy_arbiter_prompt");
      arbBtn.addEventListener("click", () => cb.onCopyArbiter(buildArbiterPrompt(snap, str), arbBtn));
      controls.appendChild(arbBtn);
    } else if (snap.room.status === "concluded" && !snap.room.verdict && needsArbiter) {
      const arbBtn = document.createElement("button");
      arbBtn.type = "button";
      arbBtn.className = "btn btn-accent";
      arbBtn.textContent = str("copy_arbiter_prompt");
      arbBtn.addEventListener("click", () => cb.onCopyArbiter(buildArbiterPrompt(snap, str), arbBtn));
      controls.appendChild(arbBtn);
    }

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "btn";
    copyBtn.textContent = str("copy_markdown");
    copyBtn.addEventListener("click", () => cb.onCopyMarkdown(copyBtn));
    controls.appendChild(copyBtn);

    // Only expose direct file download in standalone HTTP watch mode where sandbox allows downloads.
    if (cb.mode === "http") {
      const dlBtn = document.createElement("button");
      dlBtn.type = "button";
      dlBtn.className = "btn";
      dlBtn.textContent = str("download_markdown");
      dlBtn.addEventListener("click", () => cb.onDownloadMarkdown(snap.room!.room_id));
      controls.appendChild(dlBtn);
    }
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
    rText.textContent = `${formatRoundLabel(snap.room.current_round, str, snap)} / ${snap.room.max_rounds}`;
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
    retryBtn.addEventListener("click", cb.onRetry);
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

      if (snap.room.blind_locked) {
        const blindBanner = document.createElement("div");
        blindBanner.className = "notice-banner";
        blindBanner.textContent = str("blind_sealed_notice");
        main.appendChild(blindBanner);
      }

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

      // Pinned Collapsible Consensus vs Open Objections Ledger
      const ledger = snap.ledger;
      if (ledger && (ledger.agreements.length > 0 || ledger.resolved.length > 0 || ledger.unresolved.length > 0)) {
        const details = document.createElement("details");
        details.className = "ledger-panel";
        details.open = opts.ledgerExpanded;
        details.addEventListener("toggle", () => opts.onToggleLedger(details.open));

        const summary = document.createElement("summary");
        summary.className = "ledger-summary";
        const sTitle = document.createElement("span");
        sTitle.textContent = str("ledger_title");
        summary.appendChild(sTitle);
        const sCounts = document.createElement("span");
        sCounts.className = "ledger-counts";
        const okCount = ledger.agreements.length + ledger.resolved.length;
        const okChip = document.createElement("span");
        okChip.className = "count-chip ok";
        okChip.textContent = `✓ ${okCount}`;
        const warnChip = document.createElement("span");
        warnChip.className = "count-chip warn";
        warnChip.textContent = `! ${ledger.unresolved.length}`;
        sCounts.appendChild(okChip);
        sCounts.appendChild(warnChip);
        summary.appendChild(sCounts);
        details.appendChild(summary);

        const grid = document.createElement("div");
        grid.className = "ledger-grid";

        const okCol = document.createElement("div");
        okCol.className = "points-box ok";
        const okTitle = document.createElement("div");
        okTitle.className = "points-title";
        okTitle.textContent = `✓ ${str("ledger_consensus_tab")} (${okCount})`;
        okCol.appendChild(okTitle);
        if (okCount === 0) {
          const emptyP = document.createElement("div");
          emptyP.className = "verdict-sub";
          emptyP.textContent = str("ledger_empty_consensus");
          okCol.appendChild(emptyP);
        } else {
          const ul = document.createElement("ul");
          for (const ag of ledger.agreements) {
            const li = document.createElement("li");
            li.textContent = ag.text;
            ul.appendChild(li);
          }
          for (const item of ledger.resolved) {
            const li = document.createElement("li");
            const idTag = document.createElement("span");
            idTag.className = "obj-id resolved";
            idTag.textContent = `${item.id} · ${str(`obj_status_${item.status}`)}`;
            li.appendChild(idTag);
            li.appendChild(document.createTextNode(` ${item.text}`));
            if (item.note) {
              const noteSpan = document.createElement("span");
              noteSpan.className = "obj-note";
              noteSpan.textContent = ` — ${item.note}`;
              li.appendChild(noteSpan);
            }
            ul.appendChild(li);
          }
          okCol.appendChild(ul);
        }
        grid.appendChild(okCol);

        const warnCol = document.createElement("div");
        warnCol.className = "points-box warn";
        const warnTitle = document.createElement("div");
        warnTitle.className = "points-title";
        warnTitle.textContent = `! ${str("ledger_unresolved_tab")} (${ledger.unresolved.length})`;
        warnCol.appendChild(warnTitle);
        if (ledger.unresolved.length === 0) {
          const emptyP = document.createElement("div");
          emptyP.className = "verdict-sub";
          emptyP.textContent = str("ledger_empty_unresolved");
          warnCol.appendChild(emptyP);
        } else {
          const ul = document.createElement("ul");
          for (const item of ledger.unresolved) {
            const li = document.createElement("li");
            const idTag = document.createElement("span");
            idTag.className = "obj-id warn";
            idTag.textContent = item.id;
            li.appendChild(idTag);
            li.appendChild(document.createTextNode(` ${item.text} `));
            const bySpan = document.createElement("span");
            bySpan.className = "obj-note";
            bySpan.textContent = `(${item.raised_by})`;
            li.appendChild(bySpan);
            ul.appendChild(li);
          }
          warnCol.appendChild(ul);
        }
        grid.appendChild(warnCol);

        details.appendChild(grid);
        main.appendChild(details);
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

        const arbBtn = document.createElement("button");
        arbBtn.type = "button";
        const highlight = snap.room.outcome === "deadlock" || snap.room.outcome === "max_rounds";
        arbBtn.className = highlight ? "btn btn-accent" : "btn";
        arbBtn.textContent = str("copy_arbiter_prompt");
        arbBtn.addEventListener("click", () => cb.onCopyArbiter(buildArbiterPrompt(snap, str), arbBtn));
        actions.appendChild(arbBtn);

        vh.appendChild(actions);
        vc.appendChild(vh);

        const vBody = document.createElement("div");
        vBody.className = "md-body";
        vBody.appendChild(renderSafeMarkdown(snap.room.verdict, cb.onOpenLink));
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
            ab.appendChild(renderSafeMarkdown(ad.verdict, cb.onOpenLink));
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
          card.className = msg.sealed ? "msg-card is-sealed" : "msg-card";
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
          roundBadge.textContent = formatRoundLabel(msg.round, str, snap);
          who.appendChild(roundBadge);

          const stanceBadge = document.createElement("span");
          stanceBadge.className = "badge";
          stanceBadge.textContent = msg.sealed ? str("peer_sealed") : str(`stance_${msg.stance_tag}`);
          who.appendChild(stanceBadge);

          head.appendChild(who);

          const timeEl = document.createElement("time");
          timeEl.className = "msg-time";
          timeEl.textContent = msg.created_at.replace("T", " ").replace("Z", " UTC");
          head.appendChild(timeEl);

          card.appendChild(head);

          if (msg.sealed) {
            const sealedNote = document.createElement("div");
            sealedNote.className = "sealed-placeholder";
            sealedNote.textContent = str("blind_sealed_notice");
            card.appendChild(sealedNote);
          } else {
            const body = document.createElement("div");
            body.className = "md-body";
            body.appendChild(renderSafeMarkdown(msg.content, cb.onOpenLink));
            card.appendChild(body);

            if (msg.changed_mind_because) {
              const cm = document.createElement("div");
              cm.className = "changed-mind-box";
              const cmTitle = document.createElement("strong");
              cmTitle.textContent = `${str("changed_mind_label")}: `;
              cm.appendChild(cmTitle);
              cm.appendChild(document.createTextNode(msg.changed_mind_because));
              card.appendChild(cm);
            }

            if (msg.addressed_objections && msg.addressed_objections.length > 0) {
              const addrBox = document.createElement("div");
              addrBox.className = "addressed-list";
              for (const upd of msg.addressed_objections) {
                const chip = document.createElement("span");
                chip.className = `obj-id ${upd.status === "unresolved" ? "warn" : "resolved"}`;
                chip.textContent = `${upd.id} · ${str(`obj_status_${upd.status}`)}${upd.note ? `: ${upd.note}` : ""}`;
                addrBox.appendChild(chip);
              }
              card.appendChild(addrBox);
            }

            const hasAgreements = Boolean(msg.agreements && msg.agreements.length > 0);
            const hasObjItems = Boolean(msg.objection_items && msg.objection_items.length > 0);
            const hasPlainObj = Boolean(msg.objections && msg.objections.length > 0);
            if (hasAgreements || hasObjItems || hasPlainObj) {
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

              if (hasObjItems || hasPlainObj) {
                const wBox = document.createElement("div");
                wBox.className = "points-box warn";
                const pt = document.createElement("div");
                pt.className = "points-title";
                pt.textContent = `! ${str("unresolved_objections")}`;
                wBox.appendChild(pt);
                const ul = document.createElement("ul");
                if (hasObjItems) {
                  for (const item of msg.objection_items!) {
                    const li = document.createElement("li");
                    const idTag = document.createElement("span");
                    idTag.className = "obj-id warn";
                    idTag.textContent = item.id;
                    li.appendChild(idTag);
                    li.appendChild(document.createTextNode(` ${item.text}`));
                    ul.appendChild(li);
                  }
                } else {
                  for (const item of msg.objections!) {
                    const li = document.createElement("li");
                    li.textContent = item;
                    ul.appendChild(li);
                  }
                }
                wBox.appendChild(ul);
                pGrid.appendChild(wBox);
              }

              card.appendChild(pGrid);
            }
          }

          timeline.appendChild(card);
        }
      }
      main.appendChild(timeline);
    }
  }

  shell.appendChild(main);

  const jumpBtn = document.createElement("button");
  jumpBtn.id = "jump-pill";
  jumpBtn.type = "button";
  jumpBtn.className = `jump-pill ${fatalError || !userPausedAutoScroll || !snap?.messages?.length ? "hidden" : ""}`;
  jumpBtn.textContent = `↓ ${str("jump_to_latest")}`;
  jumpBtn.addEventListener("click", () => cb.onJumpToLatest(jumpBtn));
  shell.appendChild(jumpBtn);

  return shell;
}
