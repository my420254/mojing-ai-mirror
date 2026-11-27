"""
【完工事件智能路由决策策略 (Runtime Completion Route Policy)】

================================================================================
【一、模块定位与设计哲学】
当后台一个长耗时任务完成后，系统不能“盲目”去调用前端推送或开启新轮次。
必须综合评估**两个核心维度**：
1. 任务本身的递送策略 ('event.delivery_policy')；
2. 用户当前会话的物理实时状态('session_busy': 是正在热火朝天地打字聊天，还是挂机空闲)。

【二、六大决策动作 (Decision Actions)】
- 'store_only': 仅存档记录，不打扰任何人；
- 'keep_pending': 会话正忙，暂不处理，保持 pending，等用户空闲时再唤醒；
- 'provider_pending': 会话正忙，不弹窗打扰，转为在用户下一次说话时通过 AttentionPacket 悄悄注入上下文；
- 'system_activation': 会话空闲，立刻作为主动唤醒请求发往入口队列敲门；
- 'drop': 主动抛弃；
- 'expired': 超时作废。
================================================================================
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from Mojing.runtime.completion.event import RuntimeCompletionEvent

RuntimeCompletionRouteDecisionAction = Literal[
    "store_only",
    "keep_pending",
    "provider_pending",
    "system_activation",
    "drop",
    "expired",
]


@dataclass(slots=True, frozen=True)
class RuntimeCompletionRouteDecision:
    """路由决策结果不可变值对象

    【属性详解】:
        action (RuntimeCompletionRouteDecisionAction): 决策执行的动作。
        reason (str): 做出该决策的判定原因(用于可观测性与审计)。
    """

    action: RuntimeCompletionRouteDecisionAction
    reason: str = ""


class RuntimeCompletionRoutePolicy(Protocol):
    """完工事件路由策略抽象契约 (Protocol)"""

    def decide(
        self,
        event: RuntimeCompletionEvent,
        *,
        session_busy: bool,
    ) -> RuntimeCompletionRouteDecision:
        """根据完工事件属性与当前会话忙闲状态，计算最终的路由决策动作"""
        ...


class DefaultRuntimeCompletionRoutePolicy:
    """默认开箱即用的任务结果完工路由策略实现

    【判定状态机逻辑】:
    1. 过期优先：'event.is_expired()' -> "expired"；
    2. record_only: 仅落盘 -> "store_only"；
    3. next_turn_context: 下轮上下文注入 -> "provider_pending"；
    4. external_only: 仅外部可见 -> "store_only"；
    5. force_notify: 强行主动敲门 -> "system_activation"；
    6. notify_when_idle (空闲时通知):
       - 若 session_busy -> "keep_pending" (等空闲)；
       - 若 session_idle -> "system_activation" (立刻敲门)；
    7. notify_or_next_turn (【最优雅策略】通知或转下轮):
       - 若 session_busy -> "provider_pending" (不打扰当前聊天，转为下轮上下文)；
       - 若 session_idle -> "system_activation" (空闲时主动敲门)。
    """

    def decide(
        self,
        event: RuntimeCompletionEvent,
        *,
        session_busy: bool,
    ) -> RuntimeCompletionRouteDecision:
        """执行决策推导"""
        if event.is_expired():
            return RuntimeCompletionRouteDecision("expired", "completion event expired")

        policy = event.delivery_policy

        if policy == "record_only":
            return RuntimeCompletionRouteDecision("store_only", "silent completion")

        if policy == "next_turn_context":
            return RuntimeCompletionRouteDecision(
                "provider_pending", "provider-only completion"
            )

        if policy == "external_only":
            return RuntimeCompletionRouteDecision(
                "store_only", "external-only completion"
            )

        if policy == "force_notify":
            return RuntimeCompletionRouteDecision(
                "system_activation", "activation requested"
            )

        if policy == "notify_when_idle":
            if session_busy:
                return RuntimeCompletionRouteDecision("keep_pending", "session busy")
            return RuntimeCompletionRouteDecision("system_activation", "session idle")

        if policy == "notify_or_next_turn":
            if session_busy:
                return RuntimeCompletionRouteDecision(
                    "provider_pending", "session busy"
                )
            return RuntimeCompletionRouteDecision("system_activation", "session idle")

        return RuntimeCompletionRouteDecision(
            "provider_pending", "unknown policy fallback"
        )
