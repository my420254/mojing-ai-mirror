"""TaskStateStore — 任务状态存储的最小 Protocol。

TaskWorker / RuntimeServices 通过此 Protocol 记录任务生命周期：
  queued → running → succeeded / noop / triggered / failed

所有方法都在调用方 try/except 里被吞，存储层缺方法不影响主流程。
因此具体实现（例如 Mojing.storage.RuntimeTaskRepository）可以只实现需要
的方法子集——这是对 nanobot 原始设计的刻意简化。
"""

from __future__ import annotations

from typing import Protocol

from simpleclaw.runtime.task_protocol import TaskEnvelope, TaskExecutionResult


class TaskStateStore(Protocol):
    async def record_queued(
        self,
        task: TaskEnvelope,
        *,
        queue_message_id: str | None = None,
    ) -> None: ...

    async def mark_running(
        self,
        task: TaskEnvelope,
        *,
        claimed_by: str,
    ) -> None: ...

    async def mark_finished(
        self,
        task: TaskEnvelope,
        result: TaskExecutionResult,
    ) -> None: ...

    async def mark_failed(
        self,
        task: TaskEnvelope,
        error: str,
        *,
        claimed_by: str | None = None,
    ) -> None: ...
