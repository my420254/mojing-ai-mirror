"""Skin diary external generation executor."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Awaitable, Callable
import uuid

from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope, TaskExecutionResult
from Mojing.runtime.activations.skin_diary import build_skin_diary_completion_activation


def make_skin_diary_generation_executor(
    *,
    mq_submitter: Any | None = None,
    skin_diary_service: Any | None = None,
    runtime_task_repo: Any | None = None,
    activation_service: Any | None = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """Publish a SkinDiary generation request or execute local generation fallback."""

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        if mq_submitter is None:
            logger.info("executor.skin_diary: MQ submitter disabled, executing local skin diary fallback")
            return await _execute_local_skin_diary(
                task,
                skin_diary_service=skin_diary_service,
                runtime_task_repo=runtime_task_repo,
                activation_service=activation_service,
            )
        try:
            return await mq_submitter.submit(task)
        except Exception as exc:
            logger.warning("executor.skin_diary MQ submit failed: {}, falling back to local generation", exc)
            return await _execute_local_skin_diary(
                task,
                skin_diary_service=skin_diary_service,
                runtime_task_repo=runtime_task_repo,
                activation_service=activation_service,
            )

    return execute


async def _execute_local_skin_diary(
    task: TaskEnvelope,
    *,
    skin_diary_service: Any | None,
    runtime_task_repo: Any | None,
    activation_service: Any | None,
) -> TaskExecutionResult:
    payload = dict(task.payload or {})
    tenant_key = str(task.tenant_key or payload.get("tenant_key") or "").strip()
    session_key = str(task.session_key or payload.get("session_key") or f"skin_diary:{tenant_key}").strip()
    diary_date = str(payload.get("diary_date") or "").strip() or datetime.now().strftime("%Y-%m-%d")

    diary_id = f"diary_local_{uuid.uuid4().hex[:12]}"
    summary = "今日肌肤水油较平稳，局部做好舒缓与防晒，持续巩固健康肌底。"
    diary_content = {
        "diary_id": diary_id,
        "task_id": task.task_id,
        "date": diary_date,
        "title": f"{diary_date} 肌肤日常护肤日志",
        "summary": summary,
        "morning_routine": ["温和控油洁面", "平衡爽肤水", "清爽保湿乳液", "倍护防晒霜"],
        "evening_routine": ["温和卸妆洁面", "B5/积雪草舒缓修护精华", "轻盈修护面霜"],
        "skincare_tips": ["避免频繁去角质", "白天重点防晒", "晚间做好舒缓修护"],
        "status": "completed",
    }

    if skin_diary_service is not None and hasattr(skin_diary_service, "register_local_diary"):
        skin_diary_service.register_local_diary(diary_id, diary_content)

    output_patch = {
        "skinDiary": {
            "status": "completed",
            "business_ref_id": diary_id,
            "result_summary": summary,
            "diary": diary_content,
        }
    }

    if runtime_task_repo is not None:
        try:
            await runtime_task_repo.mark_succeeded(
                task.task_id,
                summary=summary,
                business_ref_type="skin_diary_result",
                business_ref_id=diary_id,
                output_json=output_patch,
            )
        except Exception as exc:
            logger.warning("executor.skin_diary mark_succeeded failed: {}", exc)

    if activation_service is not None:
        try:
            req = build_skin_diary_completion_activation(
                tenant_key=tenant_key,
                source_session_key=session_key,
                task_id=task.task_id,
                result_ref_type="skin_diary_result",
                result_id=diary_id,
                result_summary=summary,
            )
            if req is not None:
                await activation_service.enqueue(req)
        except Exception as exc:
            logger.warning("executor.skin_diary enqueue activation failed: {}", exc)

    logger.info("executor.skin_diary local generation completed: tenant={} task_id={} diary_id={}", tenant_key, task.task_id, diary_id)
    return TaskExecutionResult.succeeded(
        summary=summary,
        details={
            "diary_id": diary_id,
            "external_job_id": diary_id,
            "status": "succeeded",
        },
    )
