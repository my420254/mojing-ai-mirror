from __future__ import annotations

from Mojing.runtime.activations.models import ActivationRequest


def build_skin_diary_completion_activation(
    *,
    tenant_key: str,
    source_session_key: str,
    task_id: str,
    result_id: str,
) -> ActivationRequest:
    return ActivationRequest(
        session_key=f"main:{tenant_key}",
        tenant_key=tenant_key,
        activation_kind="skin_diary_completion",
        task_id=task_id,
        summary="肌肤日记已生成，可提醒用户查看今日护肤计划",
        reminder_text="系统触发：肌肤日记已经生成完成。请提醒用户前往肌肤日记会话查看今日的护肤计划或这次更新结果。",
        source_session_key=source_session_key,
        business_ref_type="skin_diary_result",
        business_ref_id=result_id,
        dedupe_key=f"skin_diary_completion:{tenant_key}:{task_id}",
    )
