import type { OverviewSnapshot } from "./types";

function truncateExcerpt(text: string, limit: number): string {
  const cleaned = (text || "").trim();
  if (cleaned.length <= limit) return cleaned;
  return `${cleaned.slice(0, limit).trimEnd()}...`;
}

export function formatRoundLabel(roundNum: number, str: (key: string) => string, snap: OverviewSnapshot | null): string {
  const locale = snap?.resolved_locale ?? "en";
  if (locale === "zh") {
    return `${str("round")} ${roundNum} ${snap?.ui_strings?.round_suffix ?? "轮"}`;
  }
  return `${str("round")} ${roundNum}`;
}

export function buildArbiterPrompt(snap: OverviewSnapshot, str: (key: string) => string): string {
  const room = snap.room;
  if (!room) return "";

  const outcomeLabel = room.outcome ? ` · ${str(`outcome_${room.outcome}`)}` : "";
  const lines: string[] = [
    str("arbiter_intro"),
    "",
    `## ${str("arbiter_meta_heading")}`,
    `- ${str("arbiter_room_label")}: \`${room.room_id}\``,
    `- ${str("topic")}: ${room.topic || str("unspecified")}`,
    `- ${str("arbiter_status_label")}: ${str(`status_${room.status}`)}${outcomeLabel}`,
    `- ${str("arbiter_progress_label")}: ${formatRoundLabel(room.current_round, str, snap)} / ${room.max_rounds}`,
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
      const adOutcome = str(`outcome_${ad.outcome}`);
      lines.push(`- **${ad.participant_id}** (${adOutcome}): ${truncateExcerpt(ad.verdict, 600)}`);
    }
  }

  // Prefer all unresolved objections from the canonical ledger so early core disagreements are never dropped.
  const objectionLines: string[] = [];
  if (snap.ledger && snap.ledger.unresolved.length > 0) {
    for (const item of snap.ledger.unresolved) {
      objectionLines.push(`- [${item.id} · #${item.raised_seq} · ${item.raised_by}] ${item.text}`);
    }
  } else {
    const seenObj = new Set<string>();
    for (const msg of snap.messages) {
      if (msg.sealed || !msg.objections) continue;
      for (const obj of msg.objections) {
        const normalized = obj.trim();
        if (!normalized || seenObj.has(normalized)) continue;
        seenObj.add(normalized);
        objectionLines.push(`- [#${msg.seq} · ${msg.sender}] ${normalized}`);
      }
    }
  }
  if (objectionLines.length > 0) {
    lines.push("", `## ${str("arbiter_objections_heading")}`, ...objectionLines);
  }

  const unsealed = snap.messages.filter((m) => !m.sealed);
  const recent = unsealed.slice(-4);
  if (recent.length > 0) {
    lines.push("", `## ${str("arbiter_recent_heading")}`);
    for (const msg of recent) {
      const stanceLbl = str(`stance_${msg.stance_tag}`);
      lines.push(`### #${msg.seq} · ${formatRoundLabel(msg.round, str, snap)} · ${msg.sender} (${stanceLbl})`);
      lines.push(truncateExcerpt(msg.content, 600), "");
    }
  }

  lines.push(str("arbiter_ask"));
  return lines.join("\n").trim();
}
