"""Skincare cabinet runtime executors."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

import httpx

from simpleclaw.runtime.task_protocol import TaskEnvelope, TaskExecutionResult
from Mojing.runtime.executors.http_utils import _response_body_preview, _safe_json_dict


def make_cabinet_product_research_executor(
    *,
    endpoint_url: str,
    cabinet_repo,
    timeout_s: float = 10.0,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """向护肤柜产品导入接口发 HTTP 请求，并等待业务表落库后由 monitor 判成功。"""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        payload = dict(task.payload or {})
        user_id = str(payload.get("userId") or "").strip()
        if not user_id:
            return TaskExecutionResult.failed(
                "missing userId",
                summary="cabinet product research missing userId",
            )
        try:
            async with httpx.AsyncClient(timeout=float(timeout_s)) as client:
                response = await client.post(endpoint_url, json=payload)
        except Exception as exc:
            return TaskExecutionResult.wait_external(
                summary="cabinet product research request dispatched; awaiting business visibility",
                details={
                    "request_error": str(exc),
                    "brand": str(payload.get("brand") or "").strip(),
                    "product_name": str(payload.get("productName") or "").strip(),
                    "in_cabinet": 0,
                },
            )

        body_preview = _response_body_preview(response)
        if not (200 <= response.status_code < 300):
            error = f"HTTP {response.status_code}"
            if body_preview:
                error = f"{error}: {body_preview}"
            return TaskExecutionResult.wait_external(
                summary="cabinet product research upstream accepted asynchronously; awaiting business visibility",
                details={
                    "http_status": response.status_code,
                    "response_body": body_preview,
                    "upstream_error": error,
                    "brand": str(payload.get("brand") or "").strip(),
                    "product_name": str(payload.get("productName") or "").strip(),
                    "in_cabinet": 0,
                },
            )

        data = _safe_json_dict(response)
        product_data = _cabinet_product_payload(data)
        brand = str(product_data.get("brand") or payload.get("brand") or "").strip()
        product_name = str(product_data.get("productName") or product_data.get("product_name") or payload.get("productName") or "").strip()
        if not brand or not product_name:
            return TaskExecutionResult.failed(
                "missing brand or product name",
                summary="cabinet product research response missing product identity",
                details={"http_status": response.status_code, "response_body": body_preview},
            )
        usage_status = str(payload.get("usage_status") or "").strip() or None
        try:
            product_id = await cabinet_repo.save_researched_product(
                user_id=user_id,
                brand=brand,
                product_name=product_name,
                usage_status=usage_status,
                image_url=str(payload.get("imageUrl") or "").strip(),
                category=str(product_data.get("category") or "").strip(),
                core_efficacy=product_data.get("core_efficacy") or product_data.get("coreEfficacy"),
                core_ingredients=product_data.get("core_ingredients") or product_data.get("coreIngredients"),
                risk_ingredients=product_data.get("risk_ingredients") or product_data.get("riskIngredients"),
                commercial_image=str(product_data.get("commercial_image") or product_data.get("commercialImage") or "").strip(),
                expiration_date=_coerce_date_text(product_data.get("expiration_date") or product_data.get("expirationDate")),
                storage_conditions=str(product_data.get("storage_conditions") or product_data.get("storageConditions") or "").strip(),
                specifications=str(product_data.get("specifications") or "").strip(),
            )
        except Exception as exc:
            return TaskExecutionResult.failed(
                str(exc),
                summary=f"cabinet product persistence failed: {exc}",
                details={"http_status": response.status_code, "response_body": body_preview},
            )

        return TaskExecutionResult.wait_external(
            summary=f"cabinet product record visible product_id={product_id}",
            details={
                "http_status": response.status_code,
                "product_id": product_id,
                "brand": brand,
                "product_name": product_name,
                "in_cabinet": 0,
                "business_ref_type": "skincare_cabinet_product",
                "business_ref_id": str(product_id),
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


def _cabinet_product_payload(data: dict[str, Any]) -> dict[str, Any]:
    nested = data.get("data")
    if isinstance(nested, dict):
        return nested
    result = data.get("result")
    if isinstance(result, dict):
        return result
    return data


def _coerce_date_text(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    return text[:10]
