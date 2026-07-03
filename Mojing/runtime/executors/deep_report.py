"""Deep report external service executor."""

from __future__ import annotations

from typing import Awaitable, Callable

import httpx
from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope, TaskExecutionResult
from Mojing.runtime.executors.http_utils import _response_body_preview


def make_deep_research_executor(
    endpoint_url: str,
    timeout_s: int = 10,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """向深度报告服务发 HTTP 请求。

    任务状态流转（queued / running / wait_external / failed）统一由 TaskWorker
    通过注入的 task_state_store 管理；executor 只返回 TaskExecutionResult。
    """

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        payload = task.payload
        tenant_key = payload.get("user_id", task.tenant_key or "")

        try:
            async with httpx.AsyncClient(timeout=float(timeout_s)) as client:
                response = await client.post(endpoint_url, json=payload)
        except httpx.TimeoutException:
            # 超时视为已接收（深度报告服务本身是异步的，业务上不当失败）
            logger.info(
                "executor.deep_research timeout_ok (async service): tenant={}",
                tenant_key,
            )
            return TaskExecutionResult.wait_external(
                summary="deep research timed out but upstream accepted asynchronously",
            )
        except Exception as exc:
            return TaskExecutionResult.failed(
                str(exc),
                summary=f"deep research request failed: {exc}",
            )

        if 200 <= response.status_code < 300:
            logger.info(
                "executor.deep_research ok: tenant={} status={}",
                tenant_key, response.status_code,
            )
            return TaskExecutionResult.wait_external(
                summary=f"deep research accepted: HTTP {response.status_code}",
                details={"http_status": response.status_code},
            )
        body_preview = _response_body_preview(response)
        error = f"HTTP {response.status_code}"
        if body_preview:
            error = f"{error}: {body_preview}"
        logger.warning(
            "executor.deep_research http_error: tenant={} status={} body={}",
            tenant_key, response.status_code, body_preview,
        )
        return TaskExecutionResult.failed(
            error,
            summary=f"deep research upstream error: {error}",
            details={"http_status": response.status_code, "response_body": body_preview},
        )

    return execute
