"""护肤柜(SkinVault 调研/匹配)相关运行时异步任务执行器。"""

from __future__ import annotations

import inspect
import os
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from loguru import logger

from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult


async def _lookup_skinvault_product(
    brand: str,
    product_name: str,
) -> dict[str, Any] | None:
    """向外部 SkinVault 引擎查询产品标准成分与功效资料，未命中返回 None。"""
    base_url = str(os.getenv("SKINVAULT_BASE_URL") or "").strip().rstrip("/")
    if not base_url:
        return None
    query = f"{brand} {product_name}".strip()
    try:
        async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
            resp = await client.get(
                f"{base_url}/api/v2/cabinet/products/search",
                params={"q": query, "brand": brand, "product_name": product_name},
            )
        if resp.status_code >= 400:
            return None
        data = resp.json() if resp.content else {}
        if isinstance(data, dict):
            candidates = data.get("products") or data.get("list") or data.get("data")
            if isinstance(candidates, dict):
                candidates = candidates.get("products") or candidates.get("list") or [candidates]
            if isinstance(candidates, list) and candidates:
                first = candidates[0]
                if isinstance(first, dict):
                    return first
            if data.get("product") and isinstance(data["product"], dict):
                return data["product"]
    except Exception as exc:
        logger.warning("executor.skincare_cabinet skinvault lookup failed: {}", exc)
    return None


def make_cabinet_product_research_executor(
    *,
    mq_submitter: object | None = None,
    skincare_cabinet_service: Any | None = None,
    runtime_task_repo: Any | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """向 Kafka 投递 ''skincare_cabinet.requested'' 消息，或在单机模式执行本地回退处理。"""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        if mq_submitter is not None:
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

        logger.info(
            "executor.skincare_cabinet executing local product save (MQ disabled)"
        )
        payload = dict(task.payload or {})
        tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
        brand = str(payload.get("brand") or "").strip()
        product_name = str(
            payload.get("product_name") or payload.get("productName") or ""
        ).strip()
        if not brand or not product_name:
            return TaskExecutionResult.failed(
                "missing_product_identity",
                summary="brand and product_name are required for skincare cabinet research",
            )

        if skincare_cabinet_service is None or not hasattr(
            skincare_cabinet_service, "save_researched_product"
        ):
            return TaskExecutionResult.failed(
                "cabinet_save_unavailable",
                summary="护肤柜写入未完成，不要说已经加入护肤柜。",
            )

        core_ingredients = [
            str(x).strip()
            for x in (payload.get("core_ingredients") or [])
            if str(x).strip()
        ]
        core_efficacy = payload.get("core_efficacy") or []
        category = str(payload.get("category") or "")
        risk_ingredients = payload.get("risk_ingredients") or []
        image_url = str(
            payload.get("image_url") or payload.get("imageUrl") or ""
        )
        if not core_ingredients:
            looked_up = await _lookup_skinvault_product(brand, product_name)
            if isinstance(looked_up, dict):
                core_ingredients = [
                    str(x).strip()
                    for x in (
                        looked_up.get("core_ingredients")
                        or looked_up.get("coreIngredients")
                        or []
                    )
                    if str(x).strip()
                ]
                if not core_efficacy:
                    core_efficacy = (
                        looked_up.get("core_efficacy")
                        or looked_up.get("efficacy_tags")
                        or looked_up.get("efficacyTags")
                        or []
                    )
                if not category:
                    category = str(looked_up.get("category") or "")
                if not risk_ingredients:
                    risk_ingredients = (
                        looked_up.get("risk_ingredients")
                        or looked_up.get("riskIngredients")
                        or []
                    )
        if not core_ingredients:
            return TaskExecutionResult.failed(
                "product_not_found",
                summary=f"未在成分库中检索到【{brand} {product_name}】，请核对品牌与产品全称或拍照识别后再试，暂不写入空壳记录。",
            )

        try:
            product_id = await skincare_cabinet_service.save_researched_product(
                user_id=tenant_key,
                brand=brand,
                product_name=product_name,
                category=category,
                core_efficacy=core_efficacy,
                core_ingredients=core_ingredients,
                risk_ingredients=risk_ingredients,
                image_url=image_url,
            )
        except Exception as exc:
            logger.warning("executor.skincare_cabinet local save failed: {}", exc)
            return TaskExecutionResult.failed(
                "cabinet_save_failed",
                summary="护肤柜写入失败，不要说已经加入护肤柜。",
            )
        saved_id = str(product_id or "").strip()
        if saved_id in {"", "0", "None"}:
            return TaskExecutionResult.failed(
                "cabinet_save_failed",
                summary="护肤柜写入失败，不要说已经加入护肤柜。",
            )

        summary = f"{brand} {product_name} 的资料已整理完成，已加入护肤柜。"
        output_patch = {
            "skincareCabinet": {
                "status": "completed",
                "business_ref_id": saved_id,
                "product": {
                    "id": saved_id,
                    "brand": brand,
                    "product_name": product_name,
                    "in_cabinet": 1,
                },
            }
        }

        return TaskExecutionResult.succeeded(
            summary=summary,
            details={
                "product_id": saved_id,
                "external_job_id": saved_id,
                "business_ref_type": "skincare_cabinet_product",
                "business_ref_id": saved_id,
                "output_json": output_patch,
                "status": "succeeded",
            },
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
