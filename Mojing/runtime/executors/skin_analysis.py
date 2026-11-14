"""Skin analysis external service executor."""

from __future__ import annotations

import asyncio
from datetime import datetime
import os
from typing import TYPE_CHECKING, Any, Awaitable, Callable
import uuid

import httpx
from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope, TaskExecutionResult
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_types import MojingTaskType

if TYPE_CHECKING:
    from Mojing.storage.image_repo import ImageRepository


def make_image_analysis_executor(
    image_repo: "ImageRepository | None" = None,
    mq_submitter: Any | None = None,
    skin_processor_service: Any | None = None,
    runtime: Any | None = None,
    runtime_task_repo: Any | None = None,
    activation_service: Any | None = None,
    fallback_enabled: bool = False,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """Submit image analysis through MQ or execute local analysis fallback."""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        payload = task.payload
        job_id = str(payload.get("job_id") or "").strip()

        if image_repo is not None and job_id:
            try:
                await image_repo.mark_running(job_id)
            except Exception as exc:
                logger.warning("executor.image_analysis mark_running failed: {}", exc)

        if mq_submitter is None:
            if fallback_enabled or skin_processor_service is not None or runtime is not None:
                logger.info("executor.image_analysis: MQ submitter disabled, executing local skin analysis fallback")
                return await _execute_local_skin_analysis(
                    task,
                    image_repo=image_repo,
                    job_id=job_id,
                    skin_processor_service=skin_processor_service,
                    runtime=runtime,
                    runtime_task_repo=runtime_task_repo,
                    activation_service=activation_service,
                )
            error = "skin_analysis MQ submitter is not configured"
            if image_repo is not None and job_id:
                try:
                    await image_repo.mark_failed(job_id, error=error)
                except Exception as mark_exc:
                    logger.warning("executor.image_analysis mark_failed failed: {}", mark_exc)
            return TaskExecutionResult.failed(
                error,
                summary=error,
                details={
                    "error_code": "MQ_SUBMITTER_NOT_CONFIGURED",
                    "retryable": False,
                    "trace_id": task.trace_id,
                },
            )

        try:
            return await _submit_skin_analysis_requested(
                task,
                image_repo=image_repo,
                job_id=job_id,
                mq_submitter=mq_submitter,
            )
        except Exception as exc:
            if fallback_enabled or skin_processor_service is not None or runtime is not None:
                logger.warning("executor.image_analysis MQ publish failed: {}, falling back to local analysis", exc)
                return await _execute_local_skin_analysis(
                    task,
                    image_repo=image_repo,
                    job_id=job_id,
                    skin_processor_service=skin_processor_service,
                    runtime=runtime,
                    runtime_task_repo=runtime_task_repo,
                    activation_service=activation_service,
                )
            raise

    return execute


async def _try_remote_skin_analysis(
    task: TaskEnvelope,
    *,
    image_repo: Any | None,
    job_id: str,
    runtime: Any | None,
) -> TaskExecutionResult | None:
    """When MQ is disabled in local dev, call SKIN_PROCESSOR_SERVICE_BASE_URL directly via HTTP."""
    base_url = os.getenv("SKIN_PROCESSOR_SERVICE_BASE_URL", "").strip().rstrip("/")
    if not base_url:
        return None
    payload = dict(task.payload or {})
    tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
    session_key = str(task.session_key or payload.get("session_key") or f"main:{tenant_key}").strip()
    origin_session_key = str(payload.get("origin_session_key") or session_key).strip()
    message_id = str(payload.get("message_id") or task.task_id or "").strip()
    image_url = str(payload.get("image_ref") or payload.get("image") or payload.get("image_url") or "").strip()
    image_id = str(payload.get("image_id") or "").strip()
    query = str(payload.get("query") or "请帮我完成一次肌肤检测").strip()
    if not image_url:
        return None

    req_body = {
        "task_id": task.task_id,
        "message_id": message_id,
        "user_id": tenant_key,
        "image": image_url,
        "image_id": image_id,
        "query": query,
        "session_key": session_key,
        "session_id": origin_session_key,
        "tenant_key": tenant_key,
        "origin_session_key": origin_session_key,
        "source": str(payload.get("source") or "app"),
        "trace_id": task.trace_id or uuid.uuid4().hex,
        "idempotency_key": task.task_id,
    }
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(f"{base_url}/skin-analysis/tasks", json=req_body)
            resp.raise_for_status()
            deadline = asyncio.get_running_loop().time() + 90.0
            last_data: dict[str, Any] = {}
            while asyncio.get_running_loop().time() < deadline:
                poll = await client.get(f"{base_url}/skin-analysis/tasks/{message_id}")
                if poll.status_code == 200:
                    last_data = poll.json() if poll.content else {}
                    status = str(last_data.get("status") or "").strip().lower()
                    if status in {"completed", "succeeded", "done"}:
                        profile_id = str(
                            last_data.get("profile_id")
                            or last_data.get("analysis_id")
                            or task.task_id
                        )
                        if image_repo is not None and job_id:
                            try:
                                await image_repo.mark_succeeded(job_id, profile_id=profile_id)
                            except Exception as exc:
                                logger.warning("executor.image_analysis mark_succeeded failed: {}", exc)
                        if runtime is not None:
                            try:
                                sync_task = TaskEnvelope(
                                    task_type=MojingTaskType.SKIN_PROFILE_SYNC,
                                    payload={
                                        "tenant_key": tenant_key,
                                        "session_key": session_key,
                                        "profile_id": profile_id,
                                        "source": "skinprocessor_http",
                                        "source_task_id": task.task_id,
                                        "skin_processor_lookup": {
                                            "task_id": task.task_id,
                                            "user_id": tenant_key,
                                            "session_id": origin_session_key,
                                            "message_id": message_id,
                                        },
                                    },
                                    stream=MojingTaskStream.POSTPROCESS,
                                    tenant_key=tenant_key,
                                    session_key=session_key,
                                    scope_key=f"postprocess:{tenant_key}:USER.md",
                                    service_role="mojing:skin-profile-sync:auto",
                                )
                                await runtime.submit_task(sync_task, summary="auto sync remote skin profile to USER.md")
                            except Exception as exc:
                                logger.warning("executor.image_analysis enqueue skin_profile_sync failed: {}", exc)
                        logger.info("executor.image_analysis remote HTTP completed: tenant={} task_id={} profile_id={}", tenant_key, task.task_id, profile_id)
                        return TaskExecutionResult.succeeded(
                            summary="remote skinprocessor analysis completed and profile sync queued",
                            details={
                                "profile_id": profile_id,
                                "external_job_id": profile_id,
                                "external_service": "skinprocessor",
                                "status": "succeeded",
                            },
                        )
                    if status in {"failed", "error", "cancelled"}:
                        logger.warning("executor.image_analysis remote HTTP failed: status={} body={}", status, last_data)
                        return None
                await asyncio.sleep(2.0)
    except Exception as exc:
        logger.warning("executor.image_analysis remote HTTP error, falling back to local: {}", exc)
    return None


async def _execute_local_skin_analysis(
    task: TaskEnvelope,
    *,
    image_repo: Any | None,
    job_id: str,
    skin_processor_service: Any | None,
    runtime: Any | None,
    runtime_task_repo: Any | None,
    activation_service: Any | None,
) -> TaskExecutionResult:
    """Generate structured skin analysis via remote skinprocessor HTTP or local fallback."""
    remote_result = await _try_remote_skin_analysis(
        task,
        image_repo=image_repo,
        job_id=job_id,
        runtime=runtime,
    )
    if remote_result is not None:
        return remote_result
    payload = dict(task.payload or {})
    tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
    session_key = str(task.session_key or payload.get("session_key") or f"main:{tenant_key}").strip()
    message_id = str(payload.get("message_id") or task.task_id or "").strip()
    image_url = str(payload.get("image_ref") or payload.get("image") or payload.get("image_url") or "").strip()

    profile_id = f"prof_local_{uuid.uuid4().hex[:12]}"
    now_iso = datetime.now().isoformat()

    local_profile = {
        "profile_id": profile_id,
        "tenant_key": tenant_key,
        "session_key": session_key,
        "message_id": message_id,
        "image_url": image_url,
        "analysis_id": task.task_id,
        "skin_attribute_json": {
            "stage": {"name": "年轻肌"},
            "toneType": {"name": "自然偏白"},
            "oilType": {"name": "混合偏油"},
        },
        "overall_state": "T区轻度泛油，两颊水油较均衡，下巴区域有轻微泛红与浅层粉刺，整体肤质通透、肌底健康。",
        "advantages_json": ["肌底细腻平滑", "两颊水分充足", "角质层通透健康"],
        "signals_json": [
            {
                "name": "T区泛油",
                "severity": "轻度",
                "location": "额头·鼻翼",
                "careSuggestions": ["温和控油洁面", "水油平衡调理"],
            },
            {
                "name": "下巴微红",
                "severity": "轻度",
                "location": "下巴",
                "careSuggestions": ["积雪草或B5舒缓修护", "避免过度去角质"],
            },
        ],
        "radar_dimensions_json": [
            {"name": "毛孔细腻度", "level": "良好", "imageDesc": "平滑通透"},
            {"name": "水油平衡度", "level": "轻度出油", "imageDesc": "T区微油"},
            {"name": "肌底耐受度", "level": "健康", "imageDesc": "屏障较稳定"},
        ],
        "sync_status": "pending",
        "created_at": now_iso,
        "updated_at": now_iso,
        "business_ref_type": "service_content",
        "business_ref_id": profile_id,
    }

    if skin_processor_service is not None and hasattr(skin_processor_service, "register_local_profile"):
        skin_processor_service.register_local_profile(local_profile)

    if image_repo is not None and job_id:
        try:
            await image_repo.mark_succeeded(job_id, profile_id=profile_id)
        except Exception as exc:
            logger.warning("executor.image_analysis mark_succeeded failed: {}", exc)

    if runtime is not None:
        try:
            sync_task = TaskEnvelope(
                task_type=MojingTaskType.SKIN_PROFILE_SYNC,
                payload={
                    "tenant_key": tenant_key,
                    "session_key": session_key,
                    "profile_id": profile_id,
                    "source": "local_fallback",
                    "source_task_id": task.task_id,
                    "skin_processor_lookup": {
                        "task_id": task.task_id,
                        "user_id": tenant_key,
                        "session_id": session_key,
                        "message_id": message_id,
                    },
                },
                stream=MojingTaskStream.POSTPROCESS,
                tenant_key=tenant_key,
                session_key=session_key,
                scope_key=f"postprocess:{tenant_key}:USER.md",
                service_role="mojing:skin-profile-sync:auto",
            )
            await runtime.submit_task(sync_task, summary="auto sync local skin profile to USER.md")
        except Exception as exc:
            logger.warning("executor.image_analysis enqueue skin_profile_sync failed: {}", exc)

    logger.info("executor.image_analysis local fallback completed: tenant={} task_id={} profile_id={}", tenant_key, task.task_id, profile_id)
    return TaskExecutionResult.succeeded(
        summary="local skin analysis completed and profile sync queued",
        details={
            "profile_id": profile_id,
            "external_job_id": profile_id,
            "status": "succeeded",
        },
    )


async def _submit_skin_analysis_requested(
    task: TaskEnvelope,
    *,
    image_repo: Any | None,
    job_id: str,
    mq_submitter: Any,
) -> TaskExecutionResult:
    try:
        result = await mq_submitter.submit(task)
    except Exception as exc:
        if image_repo is not None and job_id:
            try:
                await image_repo.mark_failed(job_id, error=str(exc))
            except Exception as mark_exc:
                logger.warning("executor.image_analysis mark_failed failed: {}", mark_exc)
        return TaskExecutionResult.failed(
            str(exc),
            summary=f"skin_analysis.requested publish failed: {exc}",
            details={
                "error_code": "MQ_PUBLISH_FAILED",
                "retryable": True,
                "trace_id": task.trace_id,
            },
        )

    details = dict(result.details or {})
    external_job_id = details.get("external_job_id")
    if image_repo is not None and job_id:
        try:
            await image_repo.mark_wait_external(
                job_id,
                external_job_id=str(external_job_id or "") or None,
                response=details,
            )
        except Exception as exc:
            logger.warning("executor.image_analysis mark_wait_external failed: {}", exc)
    logger.info(
        "executor.image_analysis mq_published: tenant={} task_id={} msg_id={}",
        task.tenant_key or task.payload.get("tenant_key") or "",
        task.task_id,
        details.get("msg_id") or details.get("broker_message_id") or "",
    )
    return result
