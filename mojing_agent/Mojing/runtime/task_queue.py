from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass

from Mojing.runtime.task_protocol import TaskEnvelope, TaskStream


@dataclass(slots=True)
class TaskMessage:

    stream: TaskStream
    queue_id: str
    task: TaskEnvelope


class InMemoryTaskQueue:

    def __init__(self) -> None:
        self._queues: dict[str, asyncio.Queue[TaskMessage]] = defaultdict(asyncio.Queue)
        self._counter = 0
        self._pending_counts: dict[str, int] = {}

    def has_pending(self, task_id: str) -> bool:
        tid = str(task_id or "").strip()
        return bool(tid) and self._pending_counts.get(tid, 0) > 0

    async def enqueue(self, task: TaskEnvelope) -> str:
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
        del consumer_group, consumer_name
        queue = self._queues[stream]
        first = await queue.get()
        items = [first]
        while len(items) < count and not queue.empty():
            items.append(queue.get_nowait())
        return items

    async def ack(self, message: TaskMessage, *, consumer_group: str) -> None:
        del consumer_group
        tid = str(getattr(message.task, "task_id", "") or "").strip()
        if tid:
            rem = self._pending_counts.get(tid, 0) - 1
            if rem <= 0:
                self._pending_counts.pop(tid, None)
            else:
                self._pending_counts[tid] = rem


__all__ = ["InMemoryTaskQueue", "TaskMessage"]
