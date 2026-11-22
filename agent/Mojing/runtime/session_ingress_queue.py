"""
【会话入口队列门面 (Session Ingress Queue Facade)】

================================================================================
【一、模块定位与设计哲学】
`SessionIngressQueue` 是会话所有输入消息进入智能体调度系统的“第一道收口门面”。
它包装在底层的 `SessionIngressStore` 之上，提供纯粹轻量的入队与准入（Admission）拦截能力。

【二、准入拦截钩子机制 (Admission Hook)】
- 解决痛点：系统后台有很多“尽力而为（best_effort）”的主动唤醒通知（如巡检提示、离线反思轻提示）。
  如果当它们到达时，会话正处于被真实用户高频占用的忙碌状态（Busy），这些低优先级的通知
  压根就不应该在队列里长期滞留占用内存！
- 钩子介入：通过 `add_admission_hook`，在消息入队的瞬间进行前置准入研判：
  如果返回了 `drop_summary`，该消息在入队后瞬间被标记为终态 `dropped`，
  绝不污染调度器的消费视野，实现了零阻塞的高效清洗与防抖。
================================================================================
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from Mojing.runtime.session_ingress_protocol import SessionIngressItem
from Mojing.runtime.session_ingress_state import SessionIngressStore

# 准入拦截钩子函数签名：入参为新入队的 SessionIngressItem，返回可读的丢弃原因（若放行则返回 None）
SessionIngressAdmissionHook = Callable[[SessionIngressItem], Awaitable[str | None]]


class SessionIngressQueue:
    """会话入口队列统一门面类

    【职责划分】:
    - 本层保持极简与轻量：只负责消息入队以及准入钩子执行；
    - 会话的忙闲研判 (idle/busy)、超时淘汰与真正的单轮推理派发，则由下游 `SessionTurnScheduler` 负责。
    """

    def __init__(self, store: SessionIngressStore) -> None:
        """初始化队列门面

        Args:
            store (SessionIngressStore): 底层会话入口状态存储库（如内存表或 Redis/Postgres 存储）。
        """
        self._store = store
        self._admission_hooks: list[SessionIngressAdmissionHook] = []

    @property
    def store(self) -> SessionIngressStore:
        """获取底层会话入口持久化存储库"""
        return self._store

    def add_admission_hook(self, hook: SessionIngressAdmissionHook) -> None:
        """注册入队前置准入研判钩子 (Admission Hook)

        【作用】:
        当新消息被写入队列时，钩子函数可根据系统即时状态（如当前会话是否繁忙）进行拦截。
        如果钩子返回了丢弃原因 (drop_summary)，该项入队后立刻进入终态 `dropped`，
        防止低优系统通知在用户正忙时堆积排队。
        """
        self._admission_hooks.append(hook)

    async def enqueue(self, item: SessionIngressItem) -> SessionIngressItem:
        """将一条会话输入项加入排队队列，并同步执行准入钩子研判

        Args:
            item (SessionIngressItem): 待入队的消息项。

        Returns:
            SessionIngressItem: 写入存储后的最新项（若被钩子拒绝，状态为 dropped；正常通过则为 queued）。
        """
        # 1. 物理写入底层存储，初始状态为 queued
        stored = await self._store.enqueue(item)

        # 2. 依次执行准入评估钩子
        for hook in self._admission_hooks:
            drop_summary = await hook(stored)
            # 若钩子判定放行，继续检查下一个钩子
            if drop_summary is None:
                continue
            # 若某个钩子判定需要丢弃，立刻持久化翻转状态为 dropped 并返回终态
            dropped = await self._store.mark_dropped(
                stored.ingress_id, summary=drop_summary
            )
            return dropped or stored

        # 3. 顺利通过所有准入检查，正常排队
        return stored

    async def get_next_queued(self, session_key: str) -> SessionIngressItem | None:
        """【只读窥探】查看当前会话排在队首的下一条待处理消息（不改变其状态）"""
        return await self._store.get_next_queued(session_key)

    async def claim_next_queued(
        self,
        session_key: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """【原子认领】锁定并提取当前会话下一条待处理消息，并将其原子翻转为 `dispatching` 状态"""
        return await self._store.claim_next_queued(session_key, summary=summary)
