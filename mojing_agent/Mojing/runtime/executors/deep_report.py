from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult


def make_deep_research_executor(
    *,
    submitter: Any | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """Create the single-track Kafka submitter executor for deep_research."""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        if submitter is None:
            err = "deep_research MQ submitter is unconfigured"
            logger.error("executor.deep_research failed: task_id={} err={}", task.task_id, err)
            return TaskExecutionResult.failed(
                err,
                summary=err,
                details={"error_code": "MQ_UNCONFIGURED", "retryable": False},
            )
        try:
            return await submitter.submit(task)
        except Exception as exc:
            logger.warning("executor.deep_research MQ submit failed: {}", exc)
            return TaskExecutionResult.failed(
                str(exc),
                summary=f"deep_research MQ submit failed: {exc}",
                details={"error_code": "MQ_SUBMIT_FAILED", "retryable": True},
            )

    return execute


__all__ = ["make_deep_research_executor"]
