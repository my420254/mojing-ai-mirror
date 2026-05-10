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

class DeepReportReadiness:
    """Computes business readiness for deep report tools."""

    def __init__(
        self,
        *,
        document_repo: "DocumentRepository | None" = None,
        image_repo: "ImageRepository | None" = None,
        image_analysis_readiness: "ImageAnalysisReadiness | None" = None,
        runtime_task_repo: "RuntimeTaskRepository | None" = None,
        deep_report_repo: "DeepReportRepository | None" = None,
        timezone_name: str = "Asia/Shanghai",
    ) -> None:
        self._document_repo = document_repo
        self._image_analysis_readiness = image_analysis_readiness or ImageAnalysisReadiness(
            image_repo=image_repo,
            document_repo=document_repo,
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
                message_focus="深度分析报告已经在生成中，请告诉用户不用重复触发，引导她稍后去报告页或深度报告会话查看。",
                facts=facts,
            )
        ##这里会有点生硬，引导用户上传图片
        if image_phase == "no_photo":
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="need_photo",
                phase="prerequisite_missing",
                message_focus="当前还没有皮肤照片，请先温柔引导用户上传一张清晰正脸照，等基础分析完成后再生成深度分析报告。",
                facts=facts,
            )
        if image_phase in {"uploaded", "stored"}:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="image_analysis_not_started",
                phase="prerequisite_missing",
                message_focus=(
                    "用户最近上传过图片，但基础图片分析还没有开始。"
                    "当前不要触发深度分析报告；请先让主 Agent 基于可见图片判断是否清晰、"
                    "像用户本人/正脸自拍、且和皮肤状态相关。满足条件时先触发基础图片分析，"
                    "不满足时引导用户重新上传清晰正脸照。"
                ),
                facts=facts,
            )
        ##这里不触发的原因是因为usermd未更新，所以这里是引导用户交互图片的一些细节小问题，等到usermd更新
        if image_phase in {"queued", "running", "triggered"}:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="image_analysis_running",
                phase="in_progress",
                message_focus=(
                    "用户的基础图片分析还在处理中，当前不要触发深度分析报告。"
                    "主 Agent 可以继续正常陪用户聊天、安抚情绪、基于可见照片做温和基础观察；"
                    "只有用户追问专业报告时，再说明基础分析还在处理中。"
                ),
                facts=facts,
            )

        if image_phase == "profile_available":
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="profile_not_ready",
                phase="prerequisite_missing",
                message_focus=(
                    "基础图片分析画像已经生成，但 Learned Skin Profile 还没有同步完成。"
                    "当前先不要触发深度分析报告；主 Agent 可以继续正常聊天，等待画像同步。"
                ),
                facts=facts,
            )

        if image_phase == "failed":
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="image_analysis_failed",
                phase="prerequisite_failed",
                message_focus="最近一次图片分析失败了，请引导用户重新上传一张清晰正脸照，然后再生成深度分析报告。",
                facts=facts,
            )

        if not facts["has_learned_skin_profile"] and not facts["user_md_updated_after_latest_report"]:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="profile_not_ready",
                phase="prerequisite_missing",
                message_focus=(
                    "当前还没有可用的 Learned Skin Profile，先不要生成深度分析报告。"
                    "这通常表示基础图片分析或画像同步还没完成；主 Agent 可以继续正常陪用户聊天，"
                    "不要生硬要求重新拍照，除非用户明确想生成专业报告。"
                ),
                facts=facts,
            )

        if not facts["has_fresh_image_today"] and not facts["user_md_updated_after_latest_report"]:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="need_fresh_photo",
                phase="prerequisite_stale",
                message_focus="今天还没有新的皮肤照片。为了保证报告有效性，请引导用户重新上传清晰正脸照后再生成深度分析报告。",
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
