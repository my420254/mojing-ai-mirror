from __future__ import annotations

import time

from Mojing.runtime.activations.models import ActivationRequest


def build_image_analysis_completion_activation(
    *,
    tenant_key: str,
    source_session_key: str,
    task_id: str,
    profile_id: str = "",
    expires_after_s: int = 600,
) -> ActivationRequest | None:
    tenant_key = str(tenant_key or "").strip()
    task_id = str(task_id or "").strip()
    if not tenant_key or not task_id:
        return None

    profile_id = str(profile_id or "").strip()
    expires_at_ms = int(time.time() * 1000) + max(60, int(expires_after_s)) * 1000
    return ActivationRequest(
        session_key=f"main:{tenant_key}",
        tenant_key=tenant_key,
        activation_kind="image_analysis_completion",
        task_id=task_id,
        summary="图片分析已完成，新的肤况信息已同步",
        reminder_text=(
            "系统触发：刚刚这次图片分析已经完成，新的肤况信息也同步好了。"
            "请自然告诉用户图片分析好了；如果用户之前在等深度报告或后续分析，"
            "只说现在可以继续帮她处理。"
            "不要说深度分析报告已经完成，不要说肌肤日记已经完成，不要主动调用工具。"
        ),
        source_session_key=source_session_key,
        business_ref_type="tenant_skin_profile",
        business_ref_id=profile_id or None,
        expires_at_ms=expires_at_ms,
        dedupe_key=f"image_analysis_completion:{tenant_key}:{task_id}",
    )
