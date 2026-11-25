"""Mojing 三档一次性轻量意图路由器（L0 协议级硬信号 + L1 本地 ONNX 语义分类器）。

彻底取消「规则 -> 小模型失败 -> Pro」的串行瀑布重试，单次判别直达三档执行通道之一：
- chat（Mini 档）：纯寒暄、致谢、礼貌短应答（0 工具，极速响应）；
- standard（Lite 主力档）：日常 80%+ 高频问答与常规单跳工具调用（完整工具池 + Prefix Cache）；
- hard（Pro 档）：媒体图片附件、系统事件、交互卡片回传、多步重推理与复杂工作流（Pro + Prefix Cache）。
"""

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
    """三档路由通道枚举（与 semantic_router.VALID_LANES 严格对齐）。"""

    CHAT = "chat"
    STANDARD = "standard"
    HARD = "hard"


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """单轮意图路由决策详情，用于可观测埋点、基准评测与故障诊断。"""

    lane: RouteLane
    source: str
    top1_lane: str
    top1_prob: float
    margin: float
    probs: dict[str, float]
    latency_ms: float
    error: str | None = None


# 判空保护：文本至少包含 1 个中文字、英文字母或数字才具备语义
_HAS_SEMANTIC_CHAR_RE = re.compile(r"[0-9a-zA-Z\u4e00-\u9fff]")

# L0 协议级硬信号：系统事件 / 设备照片回传协议标记
_HARD_SYSTEM_EVENTS = (
    "[设备/系统事件]",
    "[设备事件]",
    "[系统事件]",
    "照片已回传",
    "快分析事实",
)


def _l0_decision(lane: RouteLane, source: str) -> RouteDecision:
    """构造 L0 协议级硬信号决策（0 向量推理开销）。"""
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
    """将 L1 ONNX 语义路由输出映射为统一的 RouteDecision。"""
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
    """L0 仅检测协议级硬信号：媒体附件、交互卡片回传、系统事件、空文本。"""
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
    """结合 L0 协议硬信号与 L1 本地 ONNX 语义分类器输出三档路由决策（同步版）。"""
    cleaned = (message or "").strip()
    l0_res = _check_l0_protocol_signals(
        cleaned, media=media, card_id=card_id, option_id=option_id
    )
    if l0_res is not None:
        return l0_res

    sem_res = get_semantic_router().predict(cleaned)
    decision = _from_semantic_result(sem_res)

    # 若上一轮助手在追问问题且当前是极短非纯问候回复（如“好的/可以”），避免被误分到 0 工具的 Mini 档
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
    """结合 L0 协议硬信号与非阻塞 L1 异步 ONNX 语义分类器的在线三档路由入口。"""
    cleaned = (message or "").strip()
    l0_res = _check_l0_protocol_signals(
        cleaned, media=media, card_id=card_id, option_id=option_id
    )
    if l0_res is not None:
        return l0_res

    sem_res = await aroute_semantic(cleaned)
    decision = _from_semantic_result(sem_res)

    # 若上一轮助手在向用户提问，短追答统一由带全工具和历史的 STANDARD 档承接（纯问候除外）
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
    """同步三档分流便捷入口。"""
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
    """一次性三档路由（无 L2 串行回退，直接映射 Mini/Lite/Pro）。"""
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
    """供测试套件重置路由器关联状态的统一钩子。"""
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
