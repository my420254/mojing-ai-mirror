"""
【进程内异步任务队列抽象 (In-Process Async Task Queue)】

架构边界：
1. 跨服务四大领域引擎重任务（测肤、深度报告、肌肤日记、护肤柜调研）统一走 PostgreSQL Transactional Outbox + Kafka + DLQ；
2. Agent 内部轻量异步任务（postprocess、obligation_extract、memory_extract、cabinet_product_record、dream）统一由
   `InMemoryTaskQueue` 驱动进程内 `TaskWorker` 协程池消费，并由 PostgreSQL `agent.agent_runtime_tasks` DB-First 状态表
   与 `InternalTaskRecoveryService` 提供重启/崩溃零丢单自愈；
3. Redis 回归纯粹的 Cache-Aside 热缓存、分布式锁与日配额原子限流职责，不再承载 Redis Streams 消息队列。
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass

from Mojing.runtime.task_protocol import TaskEnvelope, TaskStream


@dataclass(slots=True)
class TaskMessage:
    """从队列中拉取出来的包装消息数据类。"""

    stream: TaskStream
    queue_id: str
    task: TaskEnvelope


class InMemoryTaskQueue:
    """带 task_id 引用计数防重跟踪的进程内异步队列实现。"""

    def __init__(self) -> None:
        self._queues: dict[str, asyncio.Queue[TaskMessage]] = defaultdict(asyncio.Queue)
        self._counter = 0
        self._pending_counts: dict[str, int] = {}

    def has_pending(self, task_id: str) -> bool:
        """判断指定 task_id 是否仍在内存队列等待或执行中（尚未最终 ack）。"""
        tid = str(task_id or "").strip()
        return bool(tid) and self._pending_counts.get(tid, 0) > 0

    async def enqueue(self, task: TaskEnvelope) -> str:
        """将任务推入对应 stream 内存队列并递增在途计数。"""
        self._counter += 1
        queue_id = f"mem-{self._counter}"
        tid = str(task.task_id or "").strip()
        if tid:
            self._pending_counts[tid] = self._pending_counts.get(tid, 0) + 1
        await self._queues[task.stream].put(
            TaskMessage(stream=task.stream, queue_id=queue_id, task=task)
        )
        return queue_id

    async def enqueue_if_absent(self, task: TaskEnvelope) -> str | None:
        """仅当该 task_id 当前不在内存队列/执行中时入队，供 PG 启动/巡检恢复安全幂等重放使用。"""
        if self.has_pending(task.task_id):
            return None
        return await self.enqueue(task)

    async def consume(
        self,
        stream: TaskStream,
        *,
        consumer_group: str,
        consumer_name: str,
        count: int = 1,
    ) -> list[TaskMessage]:
        """从内存队列消费消息（阻塞等待至少一条到达，随后非阻塞批量捞取）。"""
        del consumer_group, consumer_name
        queue = self._queues[stream]
        first = await queue.get()
        items = [first]
        while len(items) < count and not queue.empty():
            items.append(queue.get_nowait())
        return items

    async def ack(self, message: TaskMessage, *, consumer_group: str) -> None:
        """确认消费完成并递减该 task_id 的在途引用计数。"""
        del consumer_group
        tid = str(getattr(message.task, "task_id", "") or "").strip()
        if tid:
            rem = self._pending_counts.get(tid, 0) - 1
            if rem <= 0:
                self._pending_counts.pop(tid, None)
            else:
                self._pending_counts[tid] = rem


__all__ = ["InMemoryTaskQueue", "TaskMessage"]
