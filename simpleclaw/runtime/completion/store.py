"""
【完工事件持久化存储协议与内存实现 (Runtime Completion Event Storage)】

================================================================================
【一、模块定位与设计哲学】
本模块负责维护异步任务完工事实（`RuntimeCompletionEvent`）的存储与消费状态机流转：
1. 终态防篡改保护（Terminal State Protection）：
   - 一旦事件进入已消费终态 (`consumed`、`dropped`、`expired`)，后续重复的 `upsert`
     直接幂等返回已有记录，绝对不会将其错误重置为 `pending`，杜绝重复向用户弹窗骚扰！
2. 跨租户去重键查重 (`_find_existing_locked`)：
   - 优先通过 `event_id` 精确命中；
   - 次选通过 `(tenant_key, dedupe_key)` 命中，防止分布式并发场景下的重复创建。
3. 严格 FIFO 先来先消费（`find_oldest_pending`）：
   - 按创建时间正序排序，确保最早完成的任务结果优先呈现给大模型与用户。
================================================================================
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from typing import Protocol

from simpleclaw.runtime.completion.event import (
    RuntimeCompletionConsumeStatus,
    RuntimeCompletionDeliveryPolicy,
    RuntimeCompletionEvent,
)


def _now_ms() -> int:
    """获取当前系统毫秒时间戳"""
    return int(time.time() * 1000)


class RuntimeCompletionEventStore(Protocol):
    """完工事实事件存储抽象契约 (Protocol)"""

    async def upsert(self, event: RuntimeCompletionEvent) -> RuntimeCompletionEvent:
        """保存或幂等更新完工事件记录"""
        ...

    async def get(self, event_id: str) -> RuntimeCompletionEvent | None:
        """主键查询事件记录"""
        ...

    async def find_by_activation_ingress_id(
        self,
        ingress_id: str,
    ) -> RuntimeCompletionEvent | None:
        """根据关联的主动唤醒入口 ID 反查对应的完工事件"""
        ...

    async def find_oldest_pending(
        self,
        *,
        session_key: str,
        tenant_key: str | None = None,
        delivery_policies: set[RuntimeCompletionDeliveryPolicy] | None = None,
    ) -> RuntimeCompletionEvent | None:
        """查找指定会话中最早产生的、处于 pending 状态待消费的完工事件"""
        ...

    async def mark_activation_queued(
        self,
        event_id: str,
        *,
        ingress_id: str | None = None,
    ) -> RuntimeCompletionEvent | None:
        """标记事件已生成主动唤醒项并进入排队 (status=routed)"""
        ...

    async def mark_stored(self, event_id: str) -> RuntimeCompletionEvent | None:
        """标记事件仅作落盘归档已消费完毕 (status=consumed)"""
        ...

    async def mark_activation_consumed(
        self,
        event_id: str,
        *,
        ingress_id: str | None = None,
    ) -> RuntimeCompletionEvent | None:
        """标记通过主动唤醒成功完成对话消费 (status=consumed)"""
        ...

    async def mark_provider_consumed(self, event_id: str) -> RuntimeCompletionEvent | None:
        """标记通过下一轮上下文注意力包 AttentionPacket 消费 (status=consumed)"""
        ...

    async def mark_pending(
        self,
        event_id: str,
        *,
        reason: str | None = None,
    ) -> RuntimeCompletionEvent | None:
        """将事件重新挂起回退为 pending 状态（如主动唤醒被用户插话抢占时）"""
        ...

    async def mark_dropped(
        self,
        event_id: str,
        *,
        reason: str | None = None,
    ) -> RuntimeCompletionEvent | None:
        """标记事件已被丢弃 (status=dropped)"""
        ...

    async def mark_expired(self, event_id: str) -> RuntimeCompletionEvent | None:
        """标记事件已超时过期 (status=expired)"""
        ...


class InMemoryRuntimeCompletionEventStore:
    """内存型完工事件存储实现（协程互斥锁保护）"""

    def __init__(self) -> None:
        """初始化内存表与互斥锁"""
        self._events: dict[str, RuntimeCompletionEvent] = {}
        self._lock = asyncio.Lock()

    async def upsert(self, event: RuntimeCompletionEvent) -> RuntimeCompletionEvent:
        """幂等保存事件（终态防篡改）"""
        async with self._lock:
            existing = self._find_existing_locked(event)
            # 终态保护：若已有记录且已进入消费终态，直接返回，拒绝二次重置
            if existing is not None and existing.consume_status in {
                "consumed",
                "dropped",
                "expired",
            }:
                return existing
            stored = replace(
                event,
                event_id=existing.event_id if existing is not None else event.event_id,
                created_at_ms=existing.created_at_ms if existing is not None else event.created_at_ms,
                updated_at_ms=_now_ms(),
            )
            self._events[stored.event_id] = stored
            return stored

    async def get(self, event_id: str) -> RuntimeCompletionEvent | None:
        """根据 event_id 主键查找"""
        async with self._lock:
            return self._events.get(str(event_id or "").strip())

    async def find_by_activation_ingress_id(
        self,
        ingress_id: str,
    ) -> RuntimeCompletionEvent | None:
        """根据唤醒流水号反查关联的完工事件"""
        key = str(ingress_id or "").strip()
        if not key:
            return None
        async with self._lock:
            for event in self._events.values():
                if event.activation_ingress_id == key:
                    return event
        return None

    async def find_oldest_pending(
        self,
        *,
        session_key: str,
        tenant_key: str | None = None,
        delivery_policies: set[RuntimeCompletionDeliveryPolicy] | None = None,
    ) -> RuntimeCompletionEvent | None:
        """严格按时间正序查找当前会话最应该消费的最早 pending 事件"""
        session = str(session_key or "").strip()
        tenant = str(tenant_key or "").strip()
        policies = set(delivery_policies or set())
        async with self._lock:
            candidates = [
                event
                for event in self._events.values()
                if event.consume_status == "pending"
                and event.session_key == session
                and (not tenant or event.tenant_key == tenant)
                and (not policies or event.delivery_policy in policies)
            ]
            if not candidates:
                return None
            # 按 (创建时间, 更新时间, ID) 升序排列，FIFO
            candidates.sort(key=lambda event: (event.created_at_ms, event.updated_at_ms, event.event_id))
            return candidates[0]

    async def mark_activation_queued(
        self,
        event_id: str,
        *,
        ingress_id: str | None = None,
    ) -> RuntimeCompletionEvent | None:
        """流转到 routed 状态"""
        return await self._mark(
            event_id,
            "routed",
            consumed_by="system_activation",
            activation_ingress_id=ingress_id,
        )

    async def mark_stored(self, event_id: str) -> RuntimeCompletionEvent | None:
        """流转到已存档消费终态"""
        return await self._mark(event_id, "consumed", consumed_by="store")

    async def mark_activation_consumed(
        self,
        event_id: str,
        *,
        ingress_id: str | None = None,
    ) -> RuntimeCompletionEvent | None:
        """流转到通过主动唤醒消费终态"""
        return await self._mark(
            event_id,
            "consumed",
            consumed_by="system_activation",
            activation_ingress_id=ingress_id,
        )

    async def mark_provider_consumed(self, event_id: str) -> RuntimeCompletionEvent | None:
        """流转到通过注意力注入器消费终态"""
        return await self._mark(event_id, "consumed", consumed_by="provider")

    async def mark_pending(
        self,
        event_id: str,
        *,
        reason: str | None = None,
    ) -> RuntimeCompletionEvent | None:
        """重新退回 pending 状态待二次消费"""
        key = str(event_id or "").strip()
        async with self._lock:
            event = self._events.get(key)
            if event is None:
                return None
            updated = replace(
                event,
                consume_status="pending",
                consumed_by=None,
                error=reason if reason is not None else event.error,
                updated_at_ms=_now_ms(),
            )
            self._events[key] = updated
            return updated

    async def mark_dropped(
        self,
        event_id: str,
        *,
        reason: str | None = None,
    ) -> RuntimeCompletionEvent | None:
        """流转到 dropped 终态"""
        return await self._mark(event_id, "dropped", consumed_by="drop", error=reason)

    async def mark_expired(self, event_id: str) -> RuntimeCompletionEvent | None:
        """流转到 expired 终态"""
        return await self._mark(event_id, "expired", consumed_by="expiry")

    def _find_existing_locked(self, event: RuntimeCompletionEvent) -> RuntimeCompletionEvent | None:
        """内部查重工具：先查 ID，再查 (tenant_key, dedupe_key)"""
        if event.event_id in self._events:
            return self._events[event.event_id]
        dedupe = str(event.dedupe_key or "").strip()
        if not dedupe:
            return None
        for item in self._events.values():
            if item.tenant_key == event.tenant_key and item.dedupe_key == dedupe:
                return item
        return None

    async def _mark(
        self,
        event_id: str,
        consume_status: RuntimeCompletionConsumeStatus,
        *,
        consumed_by: str | None = None,
        activation_ingress_id: str | None = None,
        error: str | None = None,
    ) -> RuntimeCompletionEvent | None:
        """原子状态翻转内部私有函数"""
        key = str(event_id or "").strip()
        async with self._lock:
            event = self._events.get(key)
            if event is None:
                return None
            updated = replace(
                event,
                consume_status=consume_status,
                consumed_by=consumed_by if consumed_by is not None else event.consumed_by,
                activation_ingress_id=activation_ingress_id or event.activation_ingress_id,
                error=error if error is not None else event.error,
                updated_at_ms=_now_ms(),
            )
            self._events[key] = updated
            return updated
