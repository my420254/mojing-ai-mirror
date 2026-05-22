from __future__ import annotations

from Mojing.runtime.activations.models import ActivationRequest
from Mojing.runtime.task_types import MojingTaskType


def build_runtime_task_failure_activation(
    *,
    tenant_key: str,
    source_session_key: str,
    task_id: str,
    task_type: str,
    error: str = "",
    business_ref_type: str | None = None,
    business_ref_id: str | None = None,
) -> ActivationRequest | None:
    tenant_key = str(tenant_key or "").strip()
    task_id = str(task_id or "").strip()
    task_type = str(task_type or "").strip()
    if not tenant_key or not task_id:
        return None

    summary, reminder_text = _failure_copy(task_type, error)
    if not reminder_text:
        return None

    return ActivationRequest(
        session_key=f"main:{tenant_key}",
        tenant_key=tenant_key,
        activation_kind=f"{task_type}_failure",
        task_id=task_id,
        summary=summary,
        reminder_text=reminder_text,
        source_session_key=source_session_key,
        business_ref_type=business_ref_type,
        business_ref_id=business_ref_id,
        dedupe_key=f"runtime_task_failure:{tenant_key}:{task_id}",
    )


def _failure_copy(task_type: str, error: str) -> tuple[str, str]:
    del error
    if task_type == MojingTaskType.SKIN_DIARY_GENERATION:
        return (
            "肌肤日记生成失败，可询问用户是否重新生成",
            "系统触发：刚刚这次肌肤日记没有生成成功。请自然告诉用户，并询问是否需要重新生成一版；不要说已经完成。",
        )
    if task_type == MojingTaskType.IMAGE_ANALYSIS:
        return (
            "图片分析失败，可询问用户是否重新分析",
            "系统触发：刚刚这次图片分析断掉了，没有拿到结果。请自然告诉用户，并询问是否愿意重新上传一张清晰正脸照再分析一次；不要说还在分析中。",
        )
    if task_type == MojingTaskType.DEEP_RESEARCH:
        return (
            "深度分析报告生成失败，可询问用户是否重新生成",
            "系统触发：刚刚这次深度分析报告没有生成成功。请自然告诉用户，并询问是否需要重新生成一次；不要说还在生成中，也不要编造报告内容。",
        )
    return "", ""
