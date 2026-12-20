"""Telemetry helpers for peer responsiveness, turn latency, blind-opening states, and objection ledgers."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

DEFAULT_WAIT_SECONDS = 25
THINKING_WAIT_SECONDS = 40
STALE_UNREAD_SECONDS = 90.0
STALE_THINKING_SECONDS = 300.0


def parse_utc_iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        cleaned = ts[:-1] + "+00:00" if ts.endswith("Z") else ts
        return datetime.fromisoformat(cleaned).timestamp()
    except ValueError:
        return None


def compute_avg_turn_seconds_by_sender(messages: list[dict[str, Any]]) -> dict[str, float]:
    deltas: dict[str, list[float]] = {}
    for idx in range(1, len(messages)):
        prev_msg = messages[idx - 1]
        cur_msg = messages[idx]
        if prev_msg["sender"] == cur_msg["sender"]:
            continue
        t_prev = parse_utc_iso(prev_msg.get("created_at"))
        t_cur = parse_utc_iso(cur_msg.get("created_at"))
        if t_prev is not None and t_cur is not None and t_cur >= t_prev:
            deltas.setdefault(cur_msg["sender"], []).append(t_cur - t_prev)
    return {sender: round(sum(vals) / len(vals), 1) for sender, vals in deltas.items() if vals}


def build_objection_ledger(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Derive canonical objection status ledger and deduplicated agreements from visible messages."""
    items_by_id: dict[str, dict[str, Any]] = {}
    ordered_ids: list[str] = []
    legacy_items: list[dict[str, Any]] = []
    seen_agreements: set[str] = set()
    agreements: list[dict[str, Any]] = []

    for msg in messages:
        if msg.get("sealed"):
            continue
        seq = int(msg["seq"])
        sender = str(msg["sender"])
        round_num = int(msg["round"])

        for ag in msg.get("agreements") or []:
            text = str(ag).strip()
            if not text or text in seen_agreements:
                continue
            seen_agreements.add(text)
            agreements.append({"text": text, "sender": sender, "seq": seq, "round": round_num})

        obj_items = msg.get("objection_items") or []
        if obj_items:
            for item in obj_items:
                oid = str(item.get("id") or "").strip().upper()
                text = str(item.get("text") or "").strip()
                if not oid or not text:
                    continue
                if oid not in items_by_id:
                    ordered_ids.append(oid)
                items_by_id[oid] = {
                    "id": oid,
                    "text": text,
                    "status": "unresolved",
                    "raised_by": sender,
                    "raised_seq": seq,
                    "raised_round": round_num,
                    "resolved_by": None,
                    "resolved_seq": None,
                    "note": "",
                }
        else:
            for idx, obj in enumerate(msg.get("objections") or [], start=1):
                text = str(obj).strip()
                if not text:
                    continue
                legacy_items.append(
                    {
                        "id": f"M{seq}-{idx}",
                        "text": text,
                        "status": "unresolved",
                        "raised_by": sender,
                        "raised_seq": seq,
                        "raised_round": round_num,
                        "resolved_by": None,
                        "resolved_seq": None,
                        "note": "",
                        "legacy": True,
                    }
                )

        for upd in msg.get("addressed_objections") or []:
            oid = str(upd.get("id") or "").strip().upper()
            status = str(upd.get("status") or "").strip().lower()
            if oid not in items_by_id or status not in ("addressed", "conceded", "unresolved"):
                continue
            entry = items_by_id[oid]
            entry["status"] = status
            entry["resolved_by"] = None if status == "unresolved" else sender
            entry["resolved_seq"] = None if status == "unresolved" else seq
            entry["note"] = str(upd.get("note") or "").strip()

    all_items = [items_by_id[oid] for oid in ordered_ids] + legacy_items
    unresolved = [item for item in all_items if item["status"] == "unresolved"]
    resolved = [item for item in all_items if item["status"] != "unresolved"]
    return {
        "items": all_items,
        "unresolved": unresolved,
        "resolved": resolved,
        "agreements": agreements,
    }


def compute_waiting_telemetry(
    snapshot: dict[str, Any],
    norm_room: str,
    norm_me: str,
    *,
    blind_locked: bool = False,
) -> dict[str, Any]:
    messages: list[dict[str, Any]] = snapshot["messages"]
    participants: list[dict[str, Any]] = snapshot["participants"]
    me = next((p for p in participants if p["participant_id"] == norm_me), None)
    peers = [p for p in participants if p["participant_id"] != norm_me]

    my_msgs = [m for m in messages if m["sender"] == norm_me]
    my_latest_seq = my_msgs[-1]["seq"] if my_msgs else 0
    now_ts = time.time()

    if my_msgs:
        ref_ts = parse_utc_iso(my_msgs[-1].get("created_at"))
    elif me is not None:
        ref_ts = parse_utc_iso(me.get("joined_at"))
    else:
        ref_ts = None
    seconds_waiting = round(max(0.0, now_ts - ref_ts), 1) if ref_ts is not None else 0.0

    avg_by_sender = compute_avg_turn_seconds_by_sender([m for m in messages if not m.get("sealed")])
    peer_avgs = [avg_by_sender[p["participant_id"]] for p in peers if p["participant_id"] in avg_by_sender]
    peer_avg_turn = round(sum(peer_avgs) / len(peer_avgs), 1) if peer_avgs else None

    if blind_locked:
        peer_submitted_r1 = any(m["sender"] != norm_me and int(m["round"]) == 1 for m in messages)
        if my_latest_seq == 0 and peer_submitted_r1:
            detail_state = "blind_waiting"
            peer_state = "blind_waiting"
            recommended_wait = DEFAULT_WAIT_SECONDS
            next_action = (
                "Blind opening is active: your peer has already submitted their sealed Round 1 opening! "
                "Call send_and_wait with stance_tag='opening' now to submit your independent proposal and unlock both statements simultaneously."
            )
        elif my_latest_seq == 0:
            detail_state = "blind_waiting"
            peer_state = "stale" if seconds_waiting >= STALE_THINKING_SECONDS else "blind_waiting"
            recommended_wait = DEFAULT_WAIT_SECONDS
            next_action = (
                "Blind opening is active and no Round 1 statements have been submitted yet. "
                "Submit your independent opening proposal with send_and_wait(stance_tag='opening'); it stays sealed until your peer submits too."
            )
        elif not peers:
            detail_state = "not_joined"
            peer_state = "stale" if seconds_waiting >= STALE_UNREAD_SECONDS else "blind_waiting"
            recommended_wait = DEFAULT_WAIT_SECONDS
            next_action = (
                f"Blind opening is active: your Round 1 opening is sealed, waiting for a peer to join room '{norm_room}' "
                f"and submit theirs (waiting {int(seconds_waiting)}s)."
            )
        else:
            detail_state = "blind_waiting"
            peer_state = "stale" if seconds_waiting >= STALE_THINKING_SECONDS else "blind_waiting"
            recommended_wait = THINKING_WAIT_SECONDS
            next_action = (
                f"Blind opening is active: your Round 1 opening is sealed and waiting for your peer to submit theirs "
                f"(waiting {int(seconds_waiting)}s). Call wait_for_peer again with wait_seconds={recommended_wait}."
            )
        return {
            "current_round": snapshot["current_round"],
            "max_rounds": snapshot["max_rounds"],
            "peers": peers,
            "peer_state": peer_state,
            "peer_detail_state": detail_state,
            "seconds_waiting_for_reply": seconds_waiting,
            "peer_avg_turn_seconds": peer_avg_turn,
            "recommended_wait_seconds": recommended_wait,
            "next_action": next_action,
        }

    if not peers:
        detail_state = "not_joined"
        peer_state = "stale" if seconds_waiting >= STALE_UNREAD_SECONDS else "not_joined"
    elif my_latest_seq == 0:
        detail_state = "thinking"
        peer_state = "stale" if seconds_waiting >= STALE_THINKING_SECONDS else "thinking"
    elif any(int(p.get("last_read_seq") or 0) >= my_latest_seq for p in peers):
        detail_state = "thinking"
        peer_state = "stale" if seconds_waiting >= STALE_THINKING_SECONDS else "thinking"
    else:
        detail_state = "unread"
        peer_state = "stale" if seconds_waiting >= STALE_UNREAD_SECONDS else "unread"

    if peer_state == "thinking":
        recommended_wait = THINKING_WAIT_SECONDS
        next_action = (
            f"Your peer has already read your message and is actively reasoning (waiting {int(seconds_waiting)}s). "
            f"Call wait_for_peer again with wait_seconds={recommended_wait} (up to ~12 retries for deep-thinking models)."
        )
    elif peer_state == "stale":
        recommended_wait = DEFAULT_WAIT_SECONDS
        reason_hint = (
            "the peer has not joined or has not fetched your message yet (may be paused or waiting for tool approval)"
            if detail_state in ("not_joined", "unread")
            else "the peer has been thinking for over 5 minutes"
        )
        next_action = (
            f"WARNING: Peer looks stalled (waiting {int(seconds_waiting)}s; {reason_hint}). "
            "Notify the user to check the other session window rather than looping indefinitely."
        )
    elif peer_state == "unread":
        recommended_wait = DEFAULT_WAIT_SECONDS
        next_action = (
            f"Peer has joined but has not fetched your latest message yet (waiting {int(seconds_waiting)}s). "
            f"Call wait_for_peer again (wait_seconds={recommended_wait}); if still unread past 90s, warn the user."
        )
    else:
        recommended_wait = DEFAULT_WAIT_SECONDS
        next_action = (
            f"No peer has joined room '{norm_room}' yet (waiting {int(seconds_waiting)}s). "
            f"Call wait_for_peer again (wait_seconds={recommended_wait}); if still unjoined past 90s, notify the user."
        )

    return {
        "current_round": snapshot["current_round"],
        "max_rounds": snapshot["max_rounds"],
        "peers": peers,
        "peer_state": peer_state,
        "peer_detail_state": detail_state,
        "seconds_waiting_for_reply": seconds_waiting,
        "peer_avg_turn_seconds": peer_avg_turn,
        "recommended_wait_seconds": recommended_wait,
        "next_action": next_action,
    }


def enrich_participants_live_state(
    status: dict[str, Any],
    participants: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    *,
    blind_locked: bool = False,
) -> list[dict[str, Any]]:
    avg_by_sender = compute_avg_turn_seconds_by_sender([m for m in messages if not m.get("sealed")])
    latest_msg = messages[-1] if messages else None
    latest_seq = latest_msg["seq"] if latest_msg else 0
    latest_sender = latest_msg["sender"] if latest_msg else None
    now_ts = time.time()

    turns_by_sender: dict[str, int] = {}
    for m in messages:
        turns_by_sender[m["sender"]] = turns_by_sender.get(m["sender"], 0) + 1

    enriched: list[dict[str, Any]] = []
    for raw_p in participants:
        p = dict(raw_p)
        pid = p["participant_id"]
        seen_ts = parse_utc_iso(p.get("last_seen_at"))
        idle_sec = round(max(0.0, now_ts - seen_ts), 1) if seen_ts is not None else None
        p_turns = turns_by_sender.get(pid, 0)

        if status["status"] == "concluded":
            live_state = "done"
        elif blind_locked:
            live_state = "sealed" if p_turns >= 1 else "blind_waiting"
        elif latest_seq == 0:
            live_state = "thinking"
        elif latest_sender == pid:
            live_state = "waiting"
        elif int(p.get("last_read_seq") or 0) >= latest_seq:
            msg_ts = parse_utc_iso(latest_msg.get("created_at")) if latest_msg else None
            wait_sec = (now_ts - msg_ts) if msg_ts is not None else 0.0
            live_state = "stale" if wait_sec >= STALE_THINKING_SECONDS else "thinking"
        else:
            msg_ts = parse_utc_iso(latest_msg.get("created_at")) if latest_msg else None
            wait_sec = (now_ts - msg_ts) if msg_ts is not None else 0.0
            live_state = "stale" if wait_sec >= STALE_UNREAD_SECONDS else "unread"

        p["turns_used"] = p_turns
        p["avg_turn_seconds"] = avg_by_sender.get(pid)
        p["live_state"] = live_state
        p["seconds_since_seen"] = idle_sec
        enriched.append(p)
    return enriched
