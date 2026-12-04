from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult


def make_cabinet_product_research_executor(
    *,
    mq_submitter: object | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """Create the single-track Kafka submitter executor for skincare_cabinet research."""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        if mq_submitter is None:
            err = "skincare_cabinet MQ submitter is unconfigured"
            logger.error("executor.skincare_cabinet failed: task_id={} err={}", task.task_id, err)
            return TaskExecutionResult.failed(
                err,
                summary=err,
                details={"error_code": "MQ_UNCONFIGURED", "retryable": False},
            )
        try:
            submitted = mq_submitter.submit(task)  # type: ignore[attr-defined]
            if inspect.isawaitable(submitted):
                return await submitted
            return submitted
        except Exception as exc:
            logger.error(
                "executor.skincare_cabinet MQ submit failed: task_id={} err={}",
                task.task_id,
                exc,
            )
            return TaskExecutionResult.failed(
                "mq_submit_failed",
                summary="护肤品调研任务投递队列失败，等待重试。",
                details={
                    "error_code": "MQ_SUBMIT_FAILED",
                    "retryable": True,
                    "detail": str(exc),
                },
            )

    return execute


def make_cabinet_product_record_executor(
    *,
    cabinet_repo,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """Record an already-researched product into the user's skincare cabinet."""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        payload = dict(task.payload or {})
        tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
        product_id = str(payload.get("product_id") or "").strip()
        if (
            not product_id
            or product_id in {"0", "None"}
            or (product_id.lstrip("-").isdigit() and int(product_id) <= 0)
            or not tenant_key
        ):
            return TaskExecutionResult.failed(
                "invalid product_id or tenant_key",
                summary="cabinet product record invalid input",
            )

        user_id = tenant_key
        try:
            existing = await cabinet_repo.get(product_id=product_id, user_id=user_id)
        except Exception as exc:
            return TaskExecutionResult.failed(
                "skincare cabinet query failed",
                summary="cabinet product record query failed",
                details={"product_id": product_id, "reason": type(exc).__name__},
            )
        if existing is None:
            return TaskExecutionResult.failed(
                "skincare cabinet product not found",
                summary="cabinet product record product not found",
                details={"product_id": product_id},
            )
        if int(existing.get("in_cabinet") or 0) == 1:
            return TaskExecutionResult.noop(
                summary="cabinet product already in cabinet",
                details={"product_id": product_id, "in_cabinet": 1},
            )

        usage_status = str(payload.get("usage_status") or "").strip() or None
        updated = await cabinet_repo.mark_in_cabinet(
            product_id=product_id,
            user_id=user_id,
            usage_status=usage_status,
        )
        if updated is None:
            return TaskExecutionResult.failed(
                "failed to update skincare cabinet product",
                summary="cabinet product record update failed",
                details={"product_id": product_id},
            )
        return TaskExecutionResult.succeeded(
            summary="cabinet product recorded in cabinet",
            details={
                "product_id": product_id,
                "in_cabinet": 1,
                "brand": updated.get("brand"),
                "product_name": updated.get("product_name"),
            },
        )

    return execute


__all__ = [
    "make_cabinet_product_record_executor",
    "make_cabinet_product_research_executor",
]
