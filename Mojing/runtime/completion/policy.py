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

# 路由决策动作类型枚举
RuntimeCompletionRouteDecisionAction = Literal[
    "store_only",  # 仅存库，不作任何外部输出
    "keep_pending",  # 暂时挂起，等待会话空闲后再评估
    "provider_pending",  # 挂起等待下次对话，注入 AttentionProvider
    "system_activation",  # 发起主动系统唤醒，敲门通知
    "drop",  # 策略性主动丢弃
    "expired",  # 超时失效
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
        # 1. 优先检查生命周期是否已超时
        if event.is_expired():
            return RuntimeCompletionRouteDecision("expired", "completion event expired")

        policy = event.delivery_policy

        # 2. 纯记录策略
        if policy == "record_only":
            return RuntimeCompletionRouteDecision("store_only", "silent completion")

        # 3. 仅下轮上下文注入策略
        if policy == "next_turn_context":
            return RuntimeCompletionRouteDecision(
                "provider_pending", "provider-only completion"
            )

        # 4. 仅外部消费策略
        if policy == "external_only":
            return RuntimeCompletionRouteDecision(
                "store_only", "external-only completion"
            )

        # 5. 强行提醒策略
        if policy == "force_notify":
            return RuntimeCompletionRouteDecision(
                "system_activation", "activation requested"
            )

        # 6. 空闲时提醒策略(忙时挂起等待)
        if policy == "notify_when_idle":
            if session_busy:
                return RuntimeCompletionRouteDecision("keep_pending", "session busy")
            return RuntimeCompletionRouteDecision("system_activation", "session idle")

        # 7. 空闲提醒或忙时代偿降级策略(工业界最佳体验实践)
        if policy == "notify_or_next_turn":
            if session_busy:
                # 巧妙降级：正在聊别的，不弹窗插话，下轮用户说话时由大模型自然告知
                return RuntimeCompletionRouteDecision(
                    "provider_pending", "session busy"
                )
            return RuntimeCompletionRouteDecision("system_activation", "session idle")

        # 兜底保底
        return RuntimeCompletionRouteDecision(
            "provider_pending", "unknown policy fallback"
        )
