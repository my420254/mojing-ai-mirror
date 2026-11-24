"""
【会话入口状态存储协议与内存实现 (Session Ingress State Storage)】

================================================================================
【一、模块定位与设计哲学】
本模块负责维护所有待处理会话输入消息('SessionIngressItem')的状态机流转与持久化：
1. 优先级强保证队列(Priority-Aware Queue)：
   - 当多条消息在同一个会话中堆积时，'priority="high"'(真实用户发言)
     在排序算法 '_pending_sort_key' 中排在 0 位，永远享有**无条件插队特权**！
   - 系统生成的后台唤醒消息(priority="low")排在 1 位，永远只能在用户不说话的间隙捡漏执行。
2. 状态机原子翻转(Atomic Transition)：
   - 提供 'mark_dispatching'、'mark_delivered'、'mark_dropped'、'mark_superseded'、
     'mark_expired'、'mark_failed' 等严格受控的状态变更方法；
   - 更新时自动刷新 'updated_at_ms' 审计时间戳。
3. 高效的时间窗口探测：
   - 提供 'find_newer_queued'(查找相同 dedupe_key 的更新消息，用于旧消息覆盖作废)；
   - 提供 'find_newer_user_message'(查找是否有更新的真实用户消息到来，用于低优后台消息让路)。
================================================================================
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

from Mojing.runtime.timing import now_ms as _now_ms
from typing import Protocol

from Mojing.runtime.session_ingress_protocol import (
    SessionIngressItem,
    SessionIngressStatus,
)


class SessionIngressStore(Protocol):
    """会话入口排队项存储抽象契约 (Protocol)"""

    async def enqueue(self, item: SessionIngressItem) -> SessionIngressItem:
        """持久化写入新入队消息项"""
        ...

    async def get(self, ingress_id: str) -> SessionIngressItem | None:
        """根据流水号主键查询单条消息项"""
        ...

    async def get_next_queued(self, session_key: str) -> SessionIngressItem | None:
        """只读窥探指定会话当前排在首位的待消费消息"""
        ...

    async def claim_next_queued(
        self,
        session_key: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """原子抢占认领首位消息(状态置为 dispatching)"""
        ...

    async def list_pending(
        self,
        *,
        session_key: str | None = None,
        limit: int = 50,
    ) -> list[SessionIngressItem]:
        """查询指定会话或全量系统中处于排队中 (queued / dispatching) 的消息列表"""
        ...

    async def find_newer_queued(
        self,
        *,
        session_key: str,
        dedupe_key: str,
        after_created_at_ms: int,
        exclude_ingress_id: str | None = None,
    ) -> SessionIngressItem | None:
        """查找指定时间后到达、且具有相同去重键 (dedupe_key) 的更新排队项(用于作废旧项)"""
        ...

    async def find_newer_user_message(
        self,
        *,
        session_key: str,
        after_created_at_ms: int,
        exclude_ingress_id: str | None = None,
    ) -> SessionIngressItem | None:
        """查找指定时间后到达的更新用户真实发言(用于触发后台消息的主动让路抢占)"""
        ...

    async def mark_dispatching(
        self,
        ingress_id: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """标记为正在派发中"""
        ...

    async def mark_delivered(
        self,
        ingress_id: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """标记为已成功递送完成"""
        ...

    async def mark_dropped(
        self,
        ingress_id: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """标记为已被丢弃"""
        ...

    async def mark_superseded(
        self,
        ingress_id: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """标记为已被同类更新的消息覆盖顶替"""
        ...

    async def mark_expired(
        self,
        ingress_id: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """标记为超时失效"""
        ...

    async def mark_failed(
        self,
        ingress_id: str,
        error: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """标记为调度或执行失败"""
        ...


class InMemorySessionIngressStore:
    """进程内内存型会话入口存储实现(协程安全互斥锁保护，开箱即用)"""

    # 处于未决状态的状态集合
    _PENDING_STATUSES = {"queued", "dispatching"}

    def __init__(self) -> None:
        """初始化字典哈希表与并发访问锁"""
        self._items: dict[str, SessionIngressItem] = {}
        self._lock = asyncio.Lock()

    async def enqueue(self, item: SessionIngressItem) -> SessionIngressItem:
        """入队：状态初始化为 queued，刷新更新时间戳"""
        async with self._lock:
            stored = replace(item, status="queued", updated_at_ms=_now_ms())
            self._items[stored.ingress_id] = stored
            return stored

    async def get(self, ingress_id: str) -> SessionIngressItem | None:
        """主键查询"""
        async with self._lock:
            return self._items.get(ingress_id)

    async def get_next_queued(self, session_key: str) -> SessionIngressItem | None:
        """获取当前会话待消费首位项(优先级最高且到达最早)"""
        async with self._lock:
            queued = [
                item
                for item in self._items.values()
                if item.session_key == session_key and item.status == "queued"
            ]
            if not queued:
                return None
            # 按照 (优先级, 创建时间, ID) 进行多级加权排序
            queued.sort(key=_pending_sort_key)
            return queued[0]

    async def claim_next_queued(
        self,
        session_key: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """原子抢占首位项并将状态翻转为 dispatching，防止并发 Worker 重复消费"""
        async with self._lock:
            queued = [
                item
                for item in self._items.values()
                if item.session_key == session_key and item.status == "queued"
            ]
            if not queued:
                return None
            # 排序挑选最应该执行的项
            queued.sort(key=_pending_sort_key)
            item = queued[0]
            # 原子更新为派发中状态
            updated = replace(
                item,
                status="dispatching",
                summary=summary if summary is not None else item.summary,
                error=None,
                updated_at_ms=_now_ms(),
            )
            self._items[item.ingress_id] = updated
            return updated

    async def list_pending(
        self,
        *,
        session_key: str | None = None,
        limit: int = 50,
    ) -> list[SessionIngressItem]:
        """列出排队中的消息"""
        async with self._lock:
            items = [
                item
                for item in self._items.values()
                if item.status in self._PENDING_STATUSES
                and (session_key is None or item.session_key == session_key)
            ]
            items.sort(key=_pending_sort_key)
            return items[:limit]

    async def find_newer_queued(
        self,
        *,
        session_key: str,
        dedupe_key: str,
        after_created_at_ms: int,
        exclude_ingress_id: str | None = None,
    ) -> SessionIngressItem | None:
        """查找带有相同 dedupe_key 的更新排队消息(用于防抖判定)"""
        async with self._lock:
            candidates = [
                item
                for item in self._items.values()
                if item.session_key == session_key
                and item.status == "queued"
                and item.dedupe_key == dedupe_key
                and item.created_at_ms > after_created_at_ms
                and item.ingress_id != exclude_ingress_id
            ]
            if not candidates:
                return None
            # 倒序排列，优先返回最新鲜的那条候选消息
            candidates.sort(
                key=lambda item: (item.created_at_ms, item.ingress_id), reverse=True
            )
            return candidates[0]

    async def find_newer_user_message(
        self,
        *,
        session_key: str,
        after_created_at_ms: int,
        exclude_ingress_id: str | None = None,
    ) -> SessionIngressItem | None:
        """查找是否有更新的用户发言到达(用于触发低优消息让路策略)"""
        async with self._lock:
            candidates = [
                item
                for item in self._items.values()
                if item.session_key == session_key
                and item.message_type == "user_message"
                and item.created_at_ms > after_created_at_ms
                and item.ingress_id != exclude_ingress_id
                and item.status in {"queued", "dispatching", "delivered"}
            ]
            if not candidates:
                return None
            candidates.sort(
                key=lambda item: (item.created_at_ms, item.ingress_id), reverse=True
            )
            return candidates[0]

    async def mark_dispatching(
        self,
        ingress_id: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """流转到 dispatching 状态"""
        return await self._mark(ingress_id, "dispatching", summary=summary, error=None)

    async def mark_delivered(
        self,
        ingress_id: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """流转到 delivered 状态"""
        return await self._mark(ingress_id, "delivered", summary=summary, error=None)

    async def mark_dropped(
        self,
        ingress_id: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """流转到 dropped 状态"""
        return await self._mark(ingress_id, "dropped", summary=summary, error=None)

    async def mark_superseded(
        self,
        ingress_id: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """流转到 superseded 状态"""
        return await self._mark(ingress_id, "superseded", summary=summary, error=None)

    async def mark_expired(
        self,
        ingress_id: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """流转到 expired 状态"""
        return await self._mark(ingress_id, "expired", summary=summary, error=None)

    async def mark_failed(
        self,
        ingress_id: str,
        error: str,
        *,
        summary: str | None = None,
    ) -> SessionIngressItem | None:
        """流转到 failed 状态并记录异常信息"""
        return await self._mark(ingress_id, "failed", summary=summary, error=error)

    async def _mark(
        self,
        ingress_id: str,
        status: SessionIngressStatus,
        *,
        summary: str | None,
        error: str | None,
    ) -> SessionIngressItem | None:
        """状态机内部统一翻转私有工具函数"""
        async with self._lock:
            item = self._items.get(ingress_id)
            if item is None:
                return None
            updated = replace(
                item,
                status=status,
                summary=summary if summary is not None else item.summary,
                error=error,
                updated_at_ms=_now_ms(),
            )
            self._items[ingress_id] = updated
            return updated


def _priority_rank(item: SessionIngressItem) -> int:
    """优先级加权值计算：high 优先级为 0(绝对优先)，low 优先级为 1"""
    return 0 if item.priority == "high" else 1


def _pending_sort_key(item: SessionIngressItem) -> tuple[int, int, str]:
    """多级排序权重键：
    第 1 键：优先级数值(0 优于 1，确保用户发言先于系统通知)；
    第 2 键：入队时间戳 created_at_ms(先来先服务 FIFO)；
    第 3 键：流水号 ingress_id(唯一性保证，确保排序稳定非随机)。
    """
    return (_priority_rank(item), item.created_at_ms, item.ingress_id)
