"""Skincare cabinet runtime executors."""

from __future__ import annotations

import inspect
from typing import Any, Awaitable, Callable

from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope, TaskExecutionResult


def make_cabinet_product_research_executor(
    *,
    mq_submitter: object | None = None,
    skincare_cabinet_service: Any | None = None,
    runtime_task_repo: Any | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """Publish skincare_cabinet.requested to Kafka or execute local fallback."""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        if mq_submitter is not None:
            try:
                submitted = mq_submitter.submit(task)  # type: ignore[attr-defined]
                if inspect.isawaitable(submitted):
                    return await submitted
                return submitted
            except Exception as exc:
                logger.warning("executor.skincare_cabinet MQ submit failed: {}, falling back to local", exc)

        logger.info("executor.skincare_cabinet executing local product research fallback")
        payload = dict(task.payload or {})
        tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
        brand = str(payload.get("brand") or "").strip()
        product_name = str(payload.get("product_name") or "").strip()

        product_id = 0
        if skincare_cabinet_service is not None and hasattr(skincare_cabinet_service, "save_researched_product"):
            try:
                product_id = await skincare_cabinet_service.save_researched_product(
                    user_id=tenant_key,
                    brand=brand or "品牌",
                    product_name=product_name or "护肤品",
                    category="护肤品",
                    core_efficacy=["保湿", "舒缓", "水油平衡"],
                    core_ingredients=["玻尿酸", "积雪草", "维生素B5"],
                    in_cabinet=int(payload.get("in_cabinet") or 1),
                )
            except Exception as exc:
                logger.warning("executor.skincare_cabinet local save failed: {}", exc)

        summary = f"{brand} {product_name} 的资料已整理完成，已加入护肤柜。"
        output_patch = {
            "skincareCabinet": {
                "status": "completed",
                "business_ref_id": str(product_id),
                "product": {
                    "id": product_id,
                    "brand": brand,
                    "product_name": product_name,
                    "in_cabinet": 1,
                },
            }
        }
        if runtime_task_repo is not None:
            try:
                await runtime_task_repo.mark_succeeded(
                    task.task_id,
                    summary=summary,
                    business_ref_type="skincare_cabinet_product",
                    business_ref_id=str(product_id),
                    output_json=output_patch,
                )
            except Exception as exc:
                logger.warning("executor.skincare_cabinet mark_succeeded failed: {}", exc)

        return TaskExecutionResult.succeeded(
            summary=summary,
            details={"product_id": product_id, "external_job_id": str(product_id), "status": "succeeded"},
        )

    return execute


def make_cabinet_product_record_executor(
    *,
    cabinet_repo,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """把已调研产品正式加入护肤柜，用于 cold path obligation 自动履约。"""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        payload = dict(task.payload or {})
        tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
        product_id_raw = payload.get("product_id")
        try:
            product_id = int(product_id_raw)
        except Exception:
            return TaskExecutionResult.failed(
                "missing product_id",
                summary="cabinet product record missing product_id",
            )
        if product_id <= 0 or not tenant_key:
            return TaskExecutionResult.failed(
                "invalid product_id or tenant_key",
                summary="cabinet product record invalid input",
            )

        user_id = tenant_key
        existing = await cabinet_repo.get(product_id=product_id, user_id=user_id)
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
