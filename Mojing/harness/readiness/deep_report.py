"""Readiness checks for deep report capabilities."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from Mojing.harness.readiness.base import (
    ACTIVE_STATUSES,
    CapabilityDecision,
    is_after,
    status_of,
    stringify_time,
)
from Mojing.harness.readiness.image_analysis import ImageAnalysisReadiness
from Mojing.runtime.task_types import MojingTaskType

if TYPE_CHECKING:
    from Mojing.storage.deep_report_repo import DeepReportRepository
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
    from Mojing.storage.skin_profile_repo import SkinProfileRepository

class DeepReportReadiness:
    """Computes business readiness for deep report tools."""

    def __init__(
        self,
        *,
        document_repo: "DocumentRepository | None" = None,
        image_repo: "ImageRepository | None" = None,
        skin_profile_repo: "SkinProfileRepository | None" = None,
        image_analysis_readiness: "ImageAnalysisReadiness | None" = None,
        runtime_task_repo: "RuntimeTaskRepository | None" = None,
        deep_report_repo: "DeepReportRepository | None" = None,
        timezone_name: str = "Asia/Shanghai",
    ) -> None:
        self._document_repo = document_repo
        self._image_analysis_readiness = image_analysis_readiness or ImageAnalysisReadiness(
            image_repo=image_repo,
            document_repo=document_repo,
            skin_profile_repo=skin_profile_repo,
            timezone_name=timezone_name,
        )
        self._runtime_task_repo = runtime_task_repo
        self._deep_report_repo = deep_report_repo

    async def check_deep_report(self, tenant_key: str) -> CapabilityDecision:
        tenant_key = str(tenant_key or "").strip()
        if not tenant_key:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="missing_context",
                phase="blocked",
                message_focus="当前缺少用户上下文，先不要触发深度分析报告。",
            )

        facts: dict[str, Any] = {"tenant_key": tenant_key}
        image_analysis_status = await self._latest_image_analysis_status(tenant_key)
        image_phase = image_analysis_status.phase if image_analysis_status is not None else ""
        if image_analysis_status is not None:
            facts.update(image_analysis_status.facts)
            facts["image_analysis_phase"] = image_phase

        latest_image_at = (image_analysis_status.latest_job or {}).get("created_at")
        facts["latest_image_at"] = stringify_time(latest_image_at)
        facts["has_fresh_image_today"] = image_analysis_status.has_fresh_image_today

        deep_task = await self._latest_task(tenant_key, MojingTaskType.DEEP_RESEARCH)
        deep_status = status_of(deep_task)
        facts["deep_report_task_status"] = deep_status
        facts["deep_report_task_id"] = deep_task.get("task_id") if deep_task else None

        facts["has_learned_skin_profile"] = image_analysis_status.has_learned_skin_profile

        user_meta = await self._user_md_metadata(tenant_key)
        facts["user_md_updated_at"] = user_meta.get("updated_at") if user_meta else None
        facts["user_md_content_hash"] = user_meta.get("content_hash") if user_meta else None

        latest_report = await self._latest_deep_report(tenant_key, deep_task)
        facts["latest_deep_report_at"] = _report_time(latest_report)
        facts["latest_deep_report_id"] = latest_report.get("report_id") if latest_report else None
        facts["user_md_updated_after_latest_report"] = is_after(
            facts.get("user_md_updated_at"),
            facts.get("latest_deep_report_at"),
        )

        if deep_status in ACTIVE_STATUSES:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="deep_report_running",
                phase="in_progress",
                message_focus=(
                    "本次 deep_report 没有重复触发，因为已有深度分析报告任务正在生成中。"
                    "不要告诉用户新任务已经再次安排；请说明不用重复触发，稍后去报告页或深度报告会话查看。"
                ),
                facts=facts,
            )
        if image_phase == "no_photo":
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="need_photo",
                phase="prerequisite_missing",
                message_focus=(
                    "本次 deep_report 没有触发，因为当前还没有皮肤照片。"
                    "不要说已经安排或稍后会自动触发；请先温柔引导用户上传一张清晰正脸照。"
                ),
                facts=facts,
            )
        if image_phase == "asset_available":
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="image_analysis_not_started",
                phase="prerequisite_missing",
                message_focus=(
                    "本次 deep_report 没有触发，因为用户最近上传过图片，但基础图片分析还没有开始。"
                    "不要说已经安排或稍后会自动触发；请先让主 Agent 基于可见图片判断是否清晰、"
                    "像用户本人/正脸自拍、且和皮肤状态相关。满足条件时先触发基础图片分析，"
                    "不满足时引导用户重新上传清晰正脸照。基础分析触发并完成后，可以再次尝试 deep_report_chat。"
                ),
                facts=facts,
            )
        if image_phase in ACTIVE_STATUSES:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="image_analysis_running",
                phase="in_progress",
                message_focus=(
                    "本次 deep_report 没有触发，因为用户的基础图片分析还在处理中。"
                    "不要告诉用户深度报告已经安排或会自动触发；"
                    "主 Agent 可以继续正常陪用户聊天、安抚情绪、基于可见照片做温和基础观察；"
                    "等基础分析完成且话题仍在延续时，可以再次尝试 deep_report_chat。"
                ),
                facts=facts,
            )

        if image_phase == "profile_sync_pending":
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="profile_not_ready",
                phase="prerequisite_missing",
                message_focus=(
                    "本次 deep_report 没有触发，因为基础图片分析画像已经生成，但 Learned Skin Profile 还没有同步完成。"
                    "不要告诉用户深度报告已经安排或会自动触发；主 Agent 可以继续正常陪用户聊天，等待画像同步。"
                    "画像同步完成且话题仍在延续时，可以再次尝试 deep_report_chat。"
                ),
                facts=facts,
            )

        if image_phase == "profile_sync_failed":
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="profile_sync_failed",
                phase="prerequisite_failed",
                message_focus=(
                    "本次 deep_report 没有触发，因为最新图片画像同步到 USER.md 失败。"
                    "不要说报告已经安排；请提示用户稍后重试，必要时重新上传清晰正脸照。"
                ),
                facts=facts,
            )

        if image_phase == "failed":
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="image_analysis_failed",
                phase="prerequisite_failed",
                message_focus=(
                    "本次 deep_report 没有触发，因为最近一次图片分析失败了。"
                    "不要说报告已经安排；请引导用户重新上传一张清晰正脸照，然后再生成深度分析报告。"
                ),
                facts=facts,
            )

        if image_phase != "ready":
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="profile_not_ready",
                phase="prerequisite_missing",
                message_focus=(
                    "本次 deep_report 没有触发，因为最新图片分析结果还没有完成画像同步。"
                    "不要告诉用户深度报告已经安排或会自动触发；"
                    "主 Agent 可以继续正常陪用户聊天，等待 skin_profile_sync 将最新画像写入 USER.md。"
                    "同步完成且话题仍在延续时，可以再次尝试 deep_report_chat。"
                ),
                facts=facts,
            )

        if not facts["has_fresh_image_today"] and not facts["user_md_updated_after_latest_report"]:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="need_fresh_photo",
                phase="prerequisite_stale",
                message_focus=(
                    "本次 deep_report 没有触发，因为今天还没有新的皮肤照片，且当前 USER.md 没有比最新报告更新。"
                    "不要说报告已经安排；为了保证报告有效性，请引导用户重新上传清晰正脸照后再生成深度分析报告。"
                ),
                facts=facts,
            )

        return CapabilityDecision(
            allowed=True,
            capability="deep_report",
            reason="ready",
            phase="ready",
            message_focus="深度分析报告前置条件已满足，可以触发。",
            facts=facts,
        )

    async def _latest_image_analysis_status(self, tenant_key: str):
        return await self._image_analysis_readiness.get_latest_status(tenant_key)

    async def _latest_task(self, tenant_key: str, task_type: str) -> dict[str, Any] | None:
        if self._runtime_task_repo is None:
            return None
        return await self._runtime_task_repo.find_latest_task_for(
            tenant_key=tenant_key,
            task_type=str(task_type),
        )

    async def _user_md_metadata(self, tenant_key: str) -> dict[str, Any] | None:
        if self._document_repo is None or not hasattr(self._document_repo, "get_metadata"):
            return None
        return await self._document_repo.get_metadata(tenant_key, "USER.md")

    async def _latest_deep_report(
        self,
        tenant_key: str,
        deep_task: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if self._deep_report_repo is None:
            return None
        latest = await self._deep_report_repo.find_latest(tenant_key)
        report_user_id = _payload_user_id(deep_task)
        if latest is None and report_user_id and report_user_id != tenant_key:
            latest = await self._deep_report_repo.find_latest(report_user_id)
        return latest


def _payload_user_id(task: dict[str, Any] | None) -> str:
    payload = (task or {}).get("payload")
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("user_id") or "").strip()


def _report_time(report: dict[str, Any] | None) -> str | None:
    if not report:
        return None
    return stringify_time(report.get("create_time") or report.get("update_time"))
