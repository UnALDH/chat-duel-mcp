"""Markdown transcript rendering, safe filename allocation, and UTF-8 byte tail slicing."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

from .i18n import format_labeled_enum, format_round_label, get_ui_strings, resolve_locale

_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def safe_filename_stem(room_id: str) -> str:
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", room_id).strip(".-") or "room"
    base_name = stem.split(".", 1)[0].upper()
    if base_name in _WINDOWS_RESERVED_NAMES:
        stem = f"room-{stem}"
    return stem


def allocate_transcript_path(transcripts_dir: Path, room_id: str, suffix: str = "") -> Path:
    transcripts_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = safe_filename_stem(room_id)
    tag = f"_{suffix}" if suffix else ""
    base = f"{stamp}_{stem}{tag}"
    candidate = transcripts_dir / f"{base}.md"
    idx = 2
    while candidate.exists():
        candidate = transcripts_dir / f"{base}-{idx}.md"
        idx += 1
    return candidate


def tail_utf8_bytes(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    if max_bytes <= 0:
        return ""
    sliced = raw[-max_bytes:]
    idx = 0
    while idx < len(sliced) and (sliced[idx] & 0xC0) == 0x80:
        idx += 1
    trimmed = sliced[idx:].decode("utf-8", errors="ignore")
    nl = trimmed.find("\n")
    if nl != -1 and nl < len(trimmed) // 2:
        trimmed = trimmed[nl + 1 :]
    return trimmed


def sample_room_texts(
    room: dict[str, Any],
    participants: list[dict[str, Any]],
    messages: list[dict[str, Any]],
) -> list[str]:
    samples: list[str] = [str(room.get("topic") or ""), str(room.get("verdict") or "")]
    for p in participants:
        if p.get("stance"):
            samples.append(str(p["stance"]))
    for m in messages[:6]:
        if m.get("content") and not m.get("sealed"):
            samples.append(str(m["content"]))
    return samples


def render_transcript_markdown(
    room: dict[str, Any],
    participants: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    addenda: list[dict[str, Any]] | None = None,
    locale: str | None = None,
) -> str:
    resolved = resolve_locale(
        explicit_locale=locale,
        room_locale=room.get("locale"),
        sample_texts=sample_room_texts(room, participants, messages),
    )
    t = get_ui_strings(resolved)

    lines: list[str] = [
        f"# {t['transcript_title']} — `{room['room_id']}`",
        "",
        f"- **{t['topic']}:** {room.get('topic') or t['unspecified']}",
        f"- **{t['status']}:** {format_labeled_enum(resolved, 'status', room.get('status'))}",
        f"- **{t['outcome']}:** {format_labeled_enum(resolved, 'outcome', room.get('outcome'))}",
        f"- **{t['max_rounds']}:** {room.get('max_rounds')}",
    ]
    if room.get("blind_opening"):
        lines.append(f"- **{t['blind_opening_label']}:** {t['enabled_label']}")
    lines.extend(
        [
            f"- **{t['created']}:** {room.get('created_at')}",
            f"- **{t['updated']}:** {room.get('updated_at')}",
            "",
            f"## {t['participants']}",
            "",
        ]
    )
    for p in participants:
        tags = [x for x in (p.get("client_label"), p.get("model_label")) if x]
        meta = f" ({' · '.join(tags)})" if tags else ""
        stance = f" — {p['stance']}" if p.get("stance") else ""
        lines.append(f"- **`{p['participant_id']}`**{meta}{stance}")

    if room.get("verdict"):
        lines.extend(
            [
                "",
                f"## {t['final_verdict']}",
                "",
                f"> {t['concluded_by']} `{room.get('concluded_by')}` ({format_labeled_enum(resolved, 'outcome', room.get('outcome'))})",
                "",
                room["verdict"],
            ]
        )
        if room.get("changed_mind_because"):
            lines.extend(["", f"**{t['changed_mind_label']}:** {room['changed_mind_because']}"])

    if addenda:
        lines.extend(["", f"## {t['peer_addendum']}", ""])
        for item in addenda:
            outcome_fmt = format_labeled_enum(resolved, "outcome", item.get("outcome"))
            lines.append(
                f"### `{item.get('participant_id', 'peer')}` ({outcome_fmt}) · *{item.get('recorded_at', '')}*"
            )
            lines.append("")
            lines.append(item.get("verdict", ""))
            if item.get("changed_mind_because"):
                lines.extend(["", f"**{t['changed_mind_label']}:** {item['changed_mind_because']}"])
            lines.append("")

    lines.extend(["", f"## {t['debate_log']}", ""])
    for msg in messages:
        round_lbl = format_round_label(resolved, int(msg["round"]))
        stance_lbl = format_labeled_enum(resolved, "stance", msg.get("stance_tag"))
        lines.append(f"### #{msg['seq']} · {round_lbl} · `{msg['sender']}` ({stance_lbl})")
        lines.append(f"*{msg['created_at']}*")
        lines.append("")
        if msg.get("sealed"):
            lines.append(f"> {t['blind_sealed_notice']}")
            lines.append("")
            continue
        lines.append(msg["content"])
        if msg.get("changed_mind_because"):
            lines.append("")
            lines.append(f"**{t['changed_mind_label']}:** {msg['changed_mind_because']}")
        if msg.get("agreements"):
            lines.append("")
            lines.append(f"**{t['accepted_points']}:**")
            for item in msg["agreements"]:
                lines.append(f"- {item}")
        if msg.get("addressed_objections"):
            lines.append("")
            lines.append(f"**{t['addressed_objections_label']}:**")
            for upd in msg["addressed_objections"]:
                status_lbl = t.get(f"obj_status_{upd.get('status')}", upd.get("status", ""))
                note = f" — {upd['note']}" if upd.get("note") else ""
                lines.append(f"- `{upd.get('id')}` **{status_lbl}**{note}")
        if msg.get("objection_items"):
            lines.append("")
            lines.append(f"**{t['unresolved_objections']}:**")
            for item in msg["objection_items"]:
                lines.append(f"- `{item.get('id')}` {item.get('text')}")
        elif msg.get("objections"):
            lines.append("")
            lines.append(f"**{t['unresolved_objections']}:**")
            for item in msg["objections"]:
                lines.append(f"- {item}")
        lines.append("")

    return "\n".join(lines)
