"""Single-source-of-truth zero-dependency i18n dictionary for Markdown transcripts and Live Overview UI."""

from __future__ import annotations

import re
from typing import Iterable

AVAILABLE_LOCALES: tuple[dict[str, str], ...] = (
    {"code": "en", "label": "English"},
    {"code": "zh", "label": "简体中文"},
    {"code": "fr", "label": "Français"},
)

SUPPORTED_LOCALE_CODES = frozenset(item["code"] for item in AVAILABLE_LOCALES)

_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "app_title": "Chat Duel",
        "transcript_title": "Chat Duel Transcript",
        "topic": "Topic",
        "unspecified": "(unspecified)",
        "status": "Status",
        "outcome": "Outcome",
        "max_rounds": "Max Rounds",
        "created": "Created",
        "updated": "Updated",
        "participants": "Participants",
        "final_verdict": "Final Verdict",
        "concluded_by": "Concluded by",
        "peer_addendum": "Peer Closing Addendum",
        "debate_log": "Debate Log",
        "accepted_points": "Accepted points",
        "unresolved_objections": "Unresolved objections",
        "round": "Round",
        "in_progress": "in-progress",
        "status_open": "Open",
        "status_active": "Live",
        "status_concluded": "Concluded",
        "outcome_consensus": "Consensus",
        "outcome_conceded": "Conceded",
        "outcome_deadlock": "Deadlock",
        "outcome_max_rounds": "Max Rounds",
        "stance_opening": "Opening",
        "stance_rebuttal": "Rebuttal",
        "stance_proposal": "Proposal",
        "stance_concession": "Concession",
        "stance_final": "Final",
        "peer_not_joined": "Not joined",
        "peer_unread": "Waiting to read",
        "peer_thinking": "Thinking",
        "peer_waiting": "Waiting for peer",
        "peer_stale": "Possibly stalled",
        "peer_done": "Done",
        "turns_unit": "turns",
        "avg_turn_prefix": "avg",
        "sec_suffix": "s/turn",
        "select_room": "Room",
        "language": "Language",
        "copy_markdown": "Copy Markdown",
        "copied": "Copied!",
        "refresh": "Refresh",
        "no_rooms_title": "No active duel rooms yet",
        "no_rooms_hint": "Ask two AI chat windows to join the same room with chat-duel MCP, and the debate will stream live right here.",
        "no_messages_yet": "Waiting for the opening argument...",
        "auto_scroll_paused": "Auto-scroll paused",
        "jump_to_latest": "Jump to latest",
        "truncated_notice": "Earlier messages were truncated to fit the live preview size limit. Open the exported Markdown file for the full log.",
        "transcript_saved": "Transcript file",
        "connection_error": "Reconnecting to chat-duel...",
    },
    "zh": {
        "app_title": "Chat Duel 辩论直播",
        "transcript_title": "Chat Duel 辩论纪要",
        "topic": "议题",
        "unspecified": "（未指定）",
        "status": "状态",
        "outcome": "结论类型",
        "max_rounds": "轮次上限",
        "created": "创建时间",
        "updated": "更新时间",
        "participants": "参与方",
        "final_verdict": "最终裁决",
        "concluded_by": "结案方",
        "peer_addendum": "对手终局补充意见",
        "debate_log": "辩论过程记录",
        "accepted_points": "已认同的观点",
        "unresolved_objections": "尚未解决的反驳点",
        "round": "第",
        "round_suffix": "轮",
        "in_progress": "进行中",
        "status_open": "等待加入",
        "status_active": "辩论直播中",
        "status_concluded": "已结案",
        "outcome_consensus": "达成共识",
        "outcome_conceded": "一方认输",
        "outcome_deadlock": "明确分歧",
        "outcome_max_rounds": "达到轮次上限",
        "stance_opening": "开场陈述",
        "stance_rebuttal": "针对反驳",
        "stance_proposal": "折中/新提案",
        "stance_concession": "接受说服",
        "stance_final": "终局陈词",
        "peer_not_joined": "尚未进房",
        "peer_unread": "未拉取新消息",
        "peer_thinking": "深度思考中",
        "peer_waiting": "等待对手回复",
        "peer_stale": "疑似卡住/待审批",
        "peer_done": "已结束",
        "turns_unit": "轮发言",
        "avg_turn_prefix": "均耗时",
        "sec_suffix": "秒/轮",
        "select_room": "切换房间",
        "language": "语言",
        "copy_markdown": "复制纪要",
        "copied": "已复制！",
        "refresh": "刷新",
        "no_rooms_title": "当前还没有辩论房间",
        "no_rooms_hint": "让两个 AI 对话窗口通过 chat-duel 加入同一个房间，这里的概览面板就会实时直播它们的交锋过程。",
        "no_messages_yet": "正在等待第一轮开场发言…",
        "auto_scroll_paused": "已暂停自动滚底",
        "jump_to_latest": "回到最新消息",
        "truncated_notice": "为满足实时面板体积上限，部分早期发言正文已截断；完整记录请查看导出的 Markdown 纪要文件。",
        "transcript_saved": "纪要文件",
        "connection_error": "正在重连 chat-duel 服务…",
    },
    "fr": {
        "app_title": "Chat Duel",
        "transcript_title": "Compte rendu Chat Duel",
        "topic": "Sujet",
        "unspecified": "(non précisé)",
        "status": "Statut",
        "outcome": "Issue",
        "max_rounds": "Tours max",
        "created": "Créé le",
        "updated": "Mis à jour",
        "participants": "Participants",
        "final_verdict": "Verdict final",
        "concluded_by": "Conclu par",
        "peer_addendum": "Addendum de clôture du pair",
        "debate_log": "Journal du débat",
        "accepted_points": "Points acceptés",
        "unresolved_objections": "Objections non résolues",
        "round": "Tour",
        "in_progress": "en cours",
        "status_open": "Ouvert",
        "status_active": "En direct",
        "status_concluded": "Conclu",
        "outcome_consensus": "Consensus",
        "outcome_conceded": "Concédé",
        "outcome_deadlock": "Impasse",
        "outcome_max_rounds": "Limite de tours",
        "stance_opening": "Ouverture",
        "stance_rebuttal": "Réfutation",
        "stance_proposal": "Proposition",
        "stance_concession": "Concession",
        "stance_final": "Final",
        "peer_not_joined": "Non rejoint",
        "peer_unread": "Non lu",
        "peer_thinking": "Réflexion",
        "peer_waiting": "En attente du pair",
        "peer_stale": "Possiblement bloqué",
        "peer_done": "Terminé",
        "turns_unit": "tours",
        "avg_turn_prefix": "moy.",
        "sec_suffix": "s/tour",
        "select_room": "Salon",
        "language": "Langue",
        "copy_markdown": "Copier Markdown",
        "copied": "Copié !",
        "refresh": "Actualiser",
        "no_rooms_title": "Aucun salon de débat actif",
        "no_rooms_hint": "Demandez à deux fenêtres IA de rejoindre le même salon via chat-duel pour suivre le débat en direct ici.",
        "no_messages_yet": "En attente de l'argument d'ouverture…",
        "auto_scroll_paused": "Défilement auto en pause",
        "jump_to_latest": "Aller au dernier message",
        "truncated_notice": "Les premiers messages ont été tronqués pour la prévisualisation ; consultez le fichier Markdown exporté pour l'intégralité.",
        "transcript_saved": "Fichier exporté",
        "connection_error": "Reconnexion à chat-duel…",
    },
}

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_FR_DIACRITIC_RE = re.compile(r"[àâäçéèêëîïôöùûüÿœæ]", re.IGNORECASE)
_FR_STOPWORDS_RE = re.compile(
    r"\b(?:le|la|les|des|une|est|sont|pour|avec|dans|mais|nous|vous|cette|solution|proposition|cependant|donc|pourtant|merci|bonjour)\b",
    re.IGNORECASE,
)


def normalize_locale(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip().lower().replace("_", "-")
    if not cleaned:
        return None
    primary = cleaned.split("-", 1)[0]
    if primary in SUPPORTED_LOCALE_CODES:
        return primary
    if cleaned in ("chinese", "zh-cn", "zh-tw", "zh-hk", "zh-hans", "zh-hant", "cn"):
        return "zh"
    if cleaned in ("french", "francais", "français"):
        return "fr"
    if cleaned in ("english",):
        return "en"
    return None


def detect_locale_heuristic(sample_texts: Iterable[str] | None) -> str:
    if not sample_texts:
        return "en"
    joined = " ".join(t for t in sample_texts if t)
    if not joined.strip():
        return "en"
    # Even code-heavy Chinese discussions contain clear CJK characters.
    if len(_CJK_RE.findall(joined)) >= 2:
        return "zh"
    fr_diacritics = len(_FR_DIACRITIC_RE.findall(joined))
    fr_words = len(_FR_STOPWORDS_RE.findall(joined))
    if fr_diacritics >= 2 or (fr_diacritics >= 1 and fr_words >= 2) or fr_words >= 4:
        return "fr"
    return "en"


def resolve_locale(
    explicit_locale: str | None = None,
    room_locale: str | None = None,
    host_locale: str | None = None,
    sample_texts: Iterable[str] | None = None,
) -> str:
    """Deterministic priority: explicit override > room.locale > host/browser locale > heuristic > en."""
    for candidate in (explicit_locale, room_locale, host_locale):
        norm = normalize_locale(candidate)
        if norm is not None:
            return norm
    return detect_locale_heuristic(sample_texts)


def get_ui_strings(locale: str) -> dict[str, str]:
    code = normalize_locale(locale) or "en"
    base = dict(_STRINGS["en"])
    if code != "en":
        base.update(_STRINGS[code])
    base["locale"] = code
    return base


def format_labeled_enum(locale: str, prefix: str, value: str | None) -> str:
    """Format an enum for Markdown: localized label + machine-readable backticked code when non-English."""
    if not value:
        strings = get_ui_strings(locale)
        return f"`{strings['in_progress']}`"
    code = normalize_locale(locale) or "en"
    strings = get_ui_strings(code)
    label = strings.get(f"{prefix}_{value}")
    if not label or code == "en":
        return f"`{value}`"
    return f"{label} (`{value}`)"


def format_round_label(locale: str, round_num: int) -> str:
    code = normalize_locale(locale) or "en"
    strings = get_ui_strings(code)
    if code == "zh":
        return f"{strings['round']} {round_num} {strings.get('round_suffix', '轮')}"
    return f"{strings['round']} {round_num}"
