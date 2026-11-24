"""对接真实外部 SkinProcessor 服务(支持 Kafka MQ 或 HTTP 直连)的测肤图像分析任务执行器。"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
from loguru import logger

from Mojing.rag.external_report_ingestor import (
    format_skin_analysis_markdown,
    ingest_external_report_to_personal_rag,
)
from Mojing.rag.personal_rag_store import PersonalRagStore
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult
from Mojing.runtime.task_types import MojingTaskType

if TYPE_CHECKING:
    from Mojing.storage.image_repo import ImageRepository


async def _mark_image_failed_safely(image_repo: Any, job_id: str, err: str) -> None:
    if image_repo is None or not job_id:
        return
    try:
        await image_repo.mark_failed(job_id, error=err)
    except Exception as exc:
        logger.warning(
            "executor.image_analysis mark_failed skipped job_id={} err={}",
            job_id,
            exc,
        )


def make_image_analysis_executor(
    image_repo: ImageRepository | None = None,
    mq_submitter: Any | None = None,
    skin_processor_service: Any | None = None,
    runtime: Any | None = None,
    runtime_task_repo: Any | None = None,
    activation_service: Any | None = None,
    personal_rag_store: PersonalRagStore | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """通过 Kafka MQ 投递或 HTTP 直连方式向外部 SkinProcessor 服务提交图像测肤任务。"""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        payload = task.payload
        job_id = str(payload.get("job_id") or "").strip()

        if image_repo is not None and job_id:
            try:
                await image_repo.mark_running(job_id)
            except Exception as exc:
                logger.warning("executor.image_analysis mark_running failed: {}", exc)

        if mq_submitter is not None:
            return await _submit_skin_analysis_requested(
                task,
                image_repo=image_repo,
                job_id=job_id,
                mq_submitter=mq_submitter,
            )

        return await _execute_external_skin_processor_http(
            task,
            image_repo=image_repo,
            job_id=job_id,
            skin_processor_service=skin_processor_service,
            runtime=runtime,
            runtime_task_repo=runtime_task_repo,
            activation_service=activation_service,
            personal_rag_store=personal_rag_store,
        )

    return execute


async def _execute_external_skin_processor_http(
    task: TaskEnvelope,
    *,
    image_repo: Any | None,
    job_id: str,
    skin_processor_service: Any | None,
    runtime: Any | None,
    runtime_task_repo: Any | None,
    activation_service: Any | None,
    personal_rag_store: PersonalRagStore | None,
) -> TaskExecutionResult:
    """调用外部 SkinProcessor HTTP 接口(''SKIN_PROCESSOR_SERVICE_BASE_URL'')，持久化测肤结果并自动通道 A 入库 PersonalRagStore。"""
    payload = dict(task.payload or {})
    tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
    session_key = str(
        task.session_key or payload.get("session_key") or f"main:{tenant_key}"
    ).strip()
    message_id = str(payload.get("message_id") or task.task_id or "").strip()
    image_url = str(
        payload.get("image_ref")
        or payload.get("image")
        or payload.get("image_url")
        or ""
    ).strip()
    query = str(
        payload.get("query") or "请客观分析这张照片中的面部肌肤状态并给出结构化评估"
    ).strip()

    if not image_url:
        err = "image_url is required for external SkinProcessor analysis"
        await _mark_image_failed_safely(image_repo, job_id, err)
        return TaskExecutionResult.failed(
            err,
            summary=err,
            details={"error_code": "IMAGE_REQUIRED", "retryable": False},
        )

    base_url = (
        str(
            getattr(skin_processor_service, "_base_url", None)
            or os.getenv("SKIN_PROCESSOR_SERVICE_BASE_URL")
            or "https://skinprocessor-test.onrunlab.com"
        )
        .strip()
        .rstrip("/")
    )
    if not base_url:
        err = "SKIN_PROCESSOR_SERVICE_BASE_URL is not configured and MQ submitter is unavailable"
        await _mark_image_failed_safely(image_repo, job_id, err)
        return TaskExecutionResult.failed(
            err,
            summary=f"外部面部检测服务未配置（{err}），请勿声称已完成分析。",
            details={"error_code": "EXTERNAL_SERVICE_UNCONFIGURED", "retryable": False},
        )

    req_body = {
        "task_id": task.task_id,
        "message_id": message_id,
        "user_id": tenant_key,
        "session_id": session_key,
        "image": image_url,
        "query": query,
        "trace_id": str(task.trace_id or task.task_id),
    }

    try:
        async with httpx.AsyncClient(timeout=60.0, trust_env=False) as client:
            resp = await client.post(f"{base_url}/skin-analysis/tasks", json=req_body)
            if resp.status_code not in (200, 201, 202):
                raise RuntimeError(
                    f"SkinProcessor POST /skin-analysis/tasks failed: status={resp.status_code} body={resp.text[:300]}"
                )
            sc_resp = await client.get(
                f"{base_url}/skin-analysis/service-contents/by-task/{task.task_id}",
                params={"user_id": tenant_key},
            )
            sc_data = sc_resp.json() if sc_resp.status_code == 200 else {}
    except Exception as exc:
        err = f"external SkinProcessor request failed: {exc}"
        logger.warning("executor.image_analysis {}", err)
        await _mark_image_failed_safely(image_repo, job_id, err)
        return TaskExecutionResult.failed(
            err,
            summary=f"外部面部检测服务调用失败：{exc}",
            details={"error_code": "EXTERNAL_SERVICE_ERROR", "retryable": True},
        )

    service_content = (
        sc_data.get("service_content") if isinstance(sc_data, dict) else None
    )
    if not isinstance(service_content, dict):
        service_content = sc_data if isinstance(sc_data, dict) else {}

    content_meta = (
        service_content.get("content")
        if isinstance(service_content.get("content"), dict)
        else {}
    )
    summary_text = str(
        content_meta.get("summary") or "外部面部皮肤四层光学检测已完成"
    ).strip()
    detected_at = str(
        (service_content.get("timestamps") or {}).get("created_at")
        or datetime.now(UTC).isoformat()
    )
    profile_id = f"service_content:{task.task_id}:skin_analysis_result"

    db = getattr(runtime_task_repo, "_db", None)
    rag_store = personal_rag_store or (PersonalRagStore(db) if db is not None else None)
    if rag_store is not None:
        try:
            md_text, md_meta = format_skin_analysis_markdown(
                task_id=task.task_id,
                user_id=tenant_key,
                detected_at=detected_at,
                image_url=image_url,
                service_content=service_content,
            )
            await ingest_external_report_to_personal_rag(
                rag_store,
                tenant_key=tenant_key,
                report_kind="skin_analysis",
                report_id=task.task_id,
                doc_name=f"面部皮肤检测报告_{detected_at[:10]}_{task.task_id}.md",
                markdown=md_text,
                metadata=md_meta,
                recorded_at=detected_at,
            )
        except Exception as exc:
            logger.warning(
                "executor.image_analysis auto-ingest to PersonalRagStore failed: {}",
                exc,
            )

    if image_repo is not None and job_id:
        try:
            await image_repo.mark_succeeded(
                job_id,
                result={
                    "profile_id": profile_id,
                    "task_id": task.task_id,
                    "summary": summary_text,
                    "detected_at": detected_at,
                },
                external_job_id=profile_id,
            )
        except Exception as exc:
            logger.warning(
                "executor.image_analysis image_repo.mark_succeeded failed: {}", exc
            )

    if runtime is not None:
        try:
            sync_task = TaskEnvelope(
                task_type=MojingTaskType.SKIN_PROFILE_SYNC,
                payload={
                    "tenant_key": tenant_key,
                    "session_key": session_key,
                    "profile_id": profile_id,
                    "source": "skin_processor_external",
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
            await runtime.submit_task(
                sync_task, summary="auto sync external SkinProcessor profile to USER.md"
            )
        except Exception as exc:
            logger.warning(
                "executor.image_analysis enqueue skin_profile_sync failed: {}", exc
            )

    return TaskExecutionResult.succeeded(
        summary=summary_text,
        details={
            "profile_id": profile_id,
            "external_job_id": profile_id,
            "status": "succeeded",
            "business_ref_type": "skin_analysis_result",
            "business_ref_id": profile_id,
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
                logger.warning(
                    "executor.image_analysis mark_failed failed: {}", mark_exc
                )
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
