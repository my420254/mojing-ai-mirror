"""
【完工事件路由器与状态对齐调度器 (Runtime Completion Router)】

================================================================================
【一、模块定位与设计哲学】
'RuntimeCompletionRouter' 是完成事件分流的“主控交通灯”。
它串联了：
1. 完工事实事件存储库 ('RuntimeCompletionEventStore')；
2. 会话实时状态读取器 ('SessionStateReader': 查询 session 是否忙碌)；
3. 主动唤醒发射池 ('SystemActivationSink': 向会话入口队列提交敲门请求)；
4. 路由策略引擎 ('RuntimeCompletionRoutePolicy')。

【二、终态状态回填对齐机制 (RuntimeCompletionActivationTerminalHandler)】
当一个完工事件被转化为主动唤醒请求发给 'SessionIngressQueue' 后，故事并没有结束！
因为该唤醒请求可能在排队时被丢弃(dropped)、被顶替(superseded)或执行成功(delivered)。
'RuntimeCompletionActivationTerminalHandler' 充当**双向状态对齐的协调者(Reconciliation Handler)**：
- 入口项执行成功 ('delivered') -> 标记完工事件为正式消费已闭环 ('mark_activation_consumed')；
- 入口项被丢弃/顶替 ('dropped/superseded') -> 将完工事件状态退回 'pending'，保留在库里，
  确保后续依然有机会通过 'AttentionProvider' 注入给用户，做到“重要事实绝不丢失”！
================================================================================
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from Mojing.runtime.completion.event import RuntimeCompletionEvent
from Mojing.runtime.completion.policy import (
    DefaultRuntimeCompletionRoutePolicy,
    RuntimeCompletionRouteDecision,
    RuntimeCompletionRoutePolicy,
)
from Mojing.runtime.completion.store import RuntimeCompletionEventStore
from Mojing.runtime.session_ingress_protocol import SessionIngressItem
from Mojing.runtime.system_activation import SystemActivationRequest


class SessionStateReader(Protocol):
    """会话实时忙碌状态查询契约"""

    async def is_busy(self, session_key: str) -> bool:
        ...


class SystemActivationSink(Protocol):
    """系统主动唤醒请求投递接收池契约"""

    async def enqueue(self, request: SystemActivationRequest) -> str | None:
        ...


@dataclass(slots=True)
class RuntimeCompletionRouteResult:
    """完工事件路由派发结果收据

    【属性详解】:
        event (RuntimeCompletionEvent): 路由后的最新事件状态。
        decision (RuntimeCompletionRouteDecision): 路由策略推导出的决策。
        activation_ingress_id (str | None): 若转化为了系统唤醒项，记录生成的 ingress_id。
    """

    event: RuntimeCompletionEvent
    decision: RuntimeCompletionRouteDecision
    activation_ingress_id: str | None = None


class RuntimeCompletionRouter:
    """完工事件发布与分流通行路由器"""

    def __init__(
        self,
        *,
        store: RuntimeCompletionEventStore,
        session_state: SessionStateReader,
        activation_sink: SystemActivationSink | None = None,
        policy: RuntimeCompletionRoutePolicy | None = None,
    ) -> None:
        """初始化路由器

        Args:
            store: 完工事件持久化存储库。
            session_state: 会话实时状态读取器。
            activation_sink: 主动唤醒请求投递接口。
            policy: 路由决策策略引擎(默认 DefaultRuntimeCompletionRoutePolicy)。
        """
        self._store = store
        self._session_state = session_state
        self._activation_sink = activation_sink
        self._policy = policy or DefaultRuntimeCompletionRoutePolicy()

    @property
    def store(self) -> RuntimeCompletionEventStore:
        """获取底层事件存储库"""
        return self._store

    async def publish(
        self, event: RuntimeCompletionEvent
    ) -> RuntimeCompletionRouteResult:
        """发布并分流一条完工事件 (核心入口)

        【执行流程】:
        1. 幂等入库 upsert 记录事件；
        2. 查询目标会话当前是否处于 busy 状态；
        3. 调用策略引擎计算分流决策动作 (expired / drop / store_only / provider_pending / system_activation)；
        4. 执行对应的状态流转并向入口队列派发。
        """
        stored = await self._store.upsert(event)

        session_busy = await self._session_state.is_busy(stored.session_key)

        decision = self._policy.decide(stored, session_busy=session_busy)

        if decision.action == "expired":
            updated = await self._store.mark_expired(stored.event_id)
            return RuntimeCompletionRouteResult(updated or stored, decision)

        if decision.action == "drop":
            updated = await self._store.mark_dropped(
                stored.event_id, reason=decision.reason
            )
            return RuntimeCompletionRouteResult(updated or stored, decision)

        if decision.action == "store_only":
            updated = await self._store.mark_stored(stored.event_id)
            return RuntimeCompletionRouteResult(updated or stored, decision)

        if decision.action == "provider_pending":
            return RuntimeCompletionRouteResult(stored, decision)

        if decision.action == "keep_pending":
            return RuntimeCompletionRouteResult(stored, decision)

        if decision.action == "system_activation":
            if self._activation_sink is None:
                fallback = RuntimeCompletionRouteDecision(
                    "provider_pending",
                    "activation sink not configured",
                )
                return RuntimeCompletionRouteResult(stored, fallback)

            ingress_id = await self._activation_sink.enqueue(
                stored.to_activation_request()
            )
            updated = await self._store.mark_activation_queued(
                stored.event_id,
                ingress_id=ingress_id,
            )
            return RuntimeCompletionRouteResult(
                updated or stored,
                decision,
                activation_ingress_id=ingress_id,
            )

        return RuntimeCompletionRouteResult(stored, decision)


class RuntimeCompletionActivationTerminalHandler:
    """唤醒项执行终态反向协调器 (Terminal Reconciliation Handler)

    【设计考量】
    监听下游 'SessionTurnScheduler' 消费唤醒项后的最终收据，
    将状态反向对齐回完工事件库，实现全链路严格闭环。
    """

    def __init__(self, store: RuntimeCompletionEventStore) -> None:
        """初始化协调器"""
        self._store = store

    async def __call__(self, item: SessionIngressItem, status: str) -> None:
        """调度器终态回调处理

        Args:
            item: 终态的入口消息项。
            status: 调度完成终态 ("delivered", "expired", "dropped", "superseded", "failed")。
        """
        event = await self._store.find_by_activation_ingress_id(item.ingress_id)
        if event is None:
            return

        if status == "delivered":
            await self._store.mark_activation_consumed(
                event.event_id,
                ingress_id=item.ingress_id,
            )
            return

        if status == "expired":
            await self._store.mark_expired(event.event_id)
            return

        if status in {"dropped", "superseded"}:
            await self._store.mark_pending(
                event.event_id,
                reason=f"activation ingress {status}",
            )
            return

        if status == "failed":
            await self._store.mark_dropped(
                event.event_id,
                reason=item.error or "activation ingress failed",
            )
