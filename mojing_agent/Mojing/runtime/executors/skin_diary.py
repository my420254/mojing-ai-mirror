from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult


def make_skin_diary_generation_executor(
    *,
    mq_submitter: Any | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """Create the single-track Kafka submitter executor for skin_diary."""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        if mq_submitter is None:
            err = "skin_diary MQ submitter is unconfigured"
            logger.error("executor.skin_diary failed: {}", err)
            return TaskExecutionResult.failed(
                err,
                summary=err,
                details={"error_code": "MQ_UNCONFIGURED", "retryable": False},
            )
        try:
            result = await mq_submitter.submit(task)
            logger.info(
                "executor.skin_diary mq_published: tenant={} task_id={} msg_id={}",
                task.tenant_key or task.payload.get("tenant_key") or "",
                task.task_id,
                (result.details or {}).get("msg_id") or "",
            )
            return result
        except Exception as exc:
            logger.warning("executor.skin_diary MQ publish failed: {}", exc)
            return TaskExecutionResult.failed(
                str(exc),
                summary=f"skin_diary MQ publish failed: {exc}",
                details={"error_code": "MQ_SUBMIT_FAILED", "retryable": True},
            )

    return execute


__all__ = ["make_skin_diary_generation_executor"]
