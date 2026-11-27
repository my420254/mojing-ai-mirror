from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

from Mojing.agent.semantic_router import (
    SemanticRouteResult,
    aroute_semantic,
    get_semantic_router,
)


class RouteLane(str, Enum):

    CHAT = "chat"
    STANDARD = "standard"
    HARD = "hard"


@dataclass(frozen=True, slots=True)
class RouteDecision:

    lane: RouteLane
    source: str
    top1_lane: str
    top1_prob: float
    margin: float
    probs: dict[str, float]
    latency_ms: float
    error: str | None = None


_HAS_SEMANTIC_CHAR_RE = re.compile(r"[0-9a-zA-Z\u4e00-\u9fff]")

_HARD_SYSTEM_EVENTS = (
    "[设备/系统事件]",
    "[设备事件]",
    "[系统事件]",
    "照片已回传",
    "快分析事实",
)


def _l0_decision(lane: RouteLane, source: str) -> RouteDecision:
    return RouteDecision(
        lane=lane,
        source=source,
        top1_lane=lane.value,
        top1_prob=1.0,
        margin=1.0,
        probs={item.value: (1.0 if item == lane else 0.0) for item in RouteLane},
        latency_ms=0.0,
        error=None,
    )


def _from_semantic_result(res: SemanticRouteResult) -> RouteDecision:
    return RouteDecision(
        lane=RouteLane(res.lane),
        source=res.source,
        top1_lane=res.top1_lane,
        top1_prob=res.top1_prob,
        margin=res.margin,
        probs=res.probs,
        latency_ms=res.latency_ms,
        error=res.error,
    )


def _check_l0_protocol_signals(
    cleaned: str,
    *,
    media: list[str] | None = None,
    card_id: str | None = None,
    option_id: str | None = None,
) -> RouteDecision | None:
    if media and len(media) > 0:
        return _l0_decision(RouteLane.STANDARD, "l0_media")

    if card_id or option_id:
        return _l0_decision(RouteLane.STANDARD, "l0_card_action")

    if not cleaned or not _HAS_SEMANTIC_CHAR_RE.search(cleaned):
        return _l0_decision(RouteLane.CHAT, "l0_empty")

    for marker in _HARD_SYSTEM_EVENTS:
        if marker in cleaned:
            return _l0_decision(RouteLane.STANDARD, "l0_system_event")

    return None


_PURE_GREETING_OR_FAREWELL_RE = re.compile(
    r"^(?:你好|您好|哈喽|嗨|早安|早上好|下午好|晚上好|晚安|拜拜|再见|在吗|在不在|hello|hi|hey|bye|good\s*morning|good\s*night)"
    r"[呀啊哦呢嘛啦~～！!。.,，\s]*$",
    re.IGNORECASE,
)


def _should_promote_followup_to_standard(
    cleaned: str,
    last_assistant_reply: str,
    decision: RouteDecision,
) -> bool:
    if not last_assistant_reply or decision.lane != RouteLane.CHAT or len(cleaned) > 15:
        return False
    if "?" not in last_assistant_reply and "？" not in last_assistant_reply:
        return False
    if _PURE_GREETING_OR_FAREWELL_RE.match(cleaned):
        return False
    return True


def classify_turn_intent_detailed(
    message: str,
    *,
    media: list[str] | None = None,
    card_id: str | None = None,
    option_id: str | None = None,
    last_assistant_reply: str = "",
) -> RouteDecision:
    cleaned = (message or "").strip()
    l0_res = _check_l0_protocol_signals(
        cleaned, media=media, card_id=card_id, option_id=option_id
    )
    if l0_res is not None:
        return l0_res

    sem_res = get_semantic_router().predict(cleaned)
    decision = _from_semantic_result(sem_res)

    if _should_promote_followup_to_standard(cleaned, last_assistant_reply, decision):
        return RouteDecision(
            lane=RouteLane.STANDARD,
            source="l0_followup_to_standard",
            top1_lane=decision.top1_lane,
            top1_prob=decision.top1_prob,
            margin=decision.margin,
            probs=decision.probs,
            latency_ms=decision.latency_ms,
            error=decision.error,
        )
    return decision


async def aclassify_turn_intent_detailed(
    message: str,
    *,
    media: list[str] | None = None,
    card_id: str | None = None,
    option_id: str | None = None,
    last_assistant_reply: str = "",
) -> RouteDecision:
    cleaned = (message or "").strip()
    l0_res = _check_l0_protocol_signals(
        cleaned, media=media, card_id=card_id, option_id=option_id
    )
    if l0_res is not None:
        return l0_res

    sem_res = await aroute_semantic(cleaned)
    decision = _from_semantic_result(sem_res)

    if _should_promote_followup_to_standard(cleaned, last_assistant_reply, decision):
        return RouteDecision(
            lane=RouteLane.STANDARD,
            source="l0_followup_to_standard",
            top1_lane=decision.top1_lane,
            top1_prob=decision.top1_prob,
            margin=decision.margin,
            probs=decision.probs,
            latency_ms=decision.latency_ms,
            error=decision.error,
        )
    return decision


def classify_turn_intent(
    message: str,
    *,
    media: list[str] | None = None,
    card_id: str | None = None,
    option_id: str | None = None,
    last_assistant_reply: str = "",
) -> RouteLane:
    return classify_turn_intent_detailed(
        message,
        media=media,
        card_id=card_id,
        option_id=option_id,
        last_assistant_reply=last_assistant_reply,
    ).lane


async def classify_turn_intent_with_context(
    message: str,
    *,
    media: list[str] | None = None,
    card_id: str | None = None,
    option_id: str | None = None,
    recent_history: list[tuple[str, str]] | None = None,
    precomputed_decision: RouteDecision | None = None,
) -> RouteLane:
    last_assistant_reply = ""
    if recent_history:
        for role, text in reversed(recent_history):
            if role in ("assistant", "ai") and text:
                last_assistant_reply = text
                break
    decision = (
        precomputed_decision
        if precomputed_decision is not None
        else await aclassify_turn_intent_detailed(
            message,
            media=media,
            card_id=card_id,
            option_id=option_id,
            last_assistant_reply=last_assistant_reply,
        )
    )
    return decision.lane


def reset_router_cache_for_tests() -> None:
    return None


__all__ = [
    "RouteDecision",
    "RouteLane",
    "aclassify_turn_intent_detailed",
    "classify_turn_intent",
    "classify_turn_intent_detailed",
    "classify_turn_intent_with_context",
    "reset_router_cache_for_tests",
]
