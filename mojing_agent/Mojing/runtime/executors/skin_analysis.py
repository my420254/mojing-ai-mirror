from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from loguru import logger

from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult

if TYPE_CHECKING:
    from Mojing.storage.image_repo import ImageRepository


async def _mark_image_failed_safely(
    image_repo: Any | None, job_id: str, error: str
) -> None:
    if image_repo is None or not job_id:
        return
    try:
        await image_repo.mark_failed(job_id, error=error)
    except Exception as exc:
        logger.warning("executor.image_analysis mark_failed failed: {}", exc)


def make_image_analysis_executor(
    image_repo: ImageRepository | None = None,
    mq_submitter: Any | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """Create the single-track Kafka submitter executor for skin_analysis."""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        payload = task.payload if isinstance(task.payload, dict) else {}
        job_id = str(payload.get("job_id") or "").strip()

        if image_repo is not None and job_id:
            try:
                await image_repo.mark_running(job_id)
            except Exception as exc:
                logger.warning("executor.image_analysis mark_running failed: {}", exc)

        if mq_submitter is None:
            err = "skin_analysis MQ submitter is unconfigured"
            logger.error("executor.image_analysis failed: {}", err)
            await _mark_image_failed_safely(image_repo, job_id, err)
            return TaskExecutionResult.failed(
                err,
                summary=err,
                details={"error_code": "MQ_UNCONFIGURED", "retryable": False},
            )

        try:
            result = await mq_submitter.submit(task)
        except Exception as exc:
            await _mark_image_failed_safely(image_repo, job_id, str(exc))
            logger.warning("executor.image_analysis MQ publish failed: {}", exc)
            return TaskExecutionResult.failed(
                str(exc),
                summary=f"skin_analysis MQ publish failed: {exc}",
                details={"error_code": "MQ_SUBMIT_FAILED", "retryable": True},
            )

        logger.info(
            "executor.image_analysis mq_published: tenant={} job_id={} msg_id={}",
            task.tenant_key or payload.get("tenant_key") or "",
            job_id,
            (result.details or {}).get("msg_id") or "",
        )
        return result

    return execute


__all__ = ["make_image_analysis_executor"]
