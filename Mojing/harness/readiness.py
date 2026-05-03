"""Capability readiness checks for Mojing tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from Mojing.runtime.task_types import MojingTaskType

if TYPE_CHECKING:
    from Mojing.storage.deep_report_repo import DeepReportRepository
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository

_ACTIVE_STATUSES = {"queued", "running", "triggered"}
_LEARNED_SKIN_PROFILE_HEADING = "## Learned Skin Profile"


@dataclass(slots=True)
class CapabilityDecision:
    allowed: bool
    capability: str
    reason: str = ""
    phase: str = ""
    message_focus: str = ""
    facts: dict[str, Any] = field(default_factory=dict)


class CapabilityReadinessService:
    """Computes business readiness for tool capabilities."""

    def __init__(
        self,
        *,
        document_repo: "DocumentRepository | None" = None,
        image_repo: "ImageRepository | None" = None,
        runtime_task_repo: "RuntimeTaskRepository | None" = None,
        deep_report_repo: "DeepReportRepository | None" = None,
        timezone_name: str = "Asia/Shanghai",
    ) -> None:
        self._document_repo = document_repo
        self._image_repo = image_repo
        self._runtime_task_repo = runtime_task_repo
        self._deep_report_repo = deep_report_repo
        self._tz = ZoneInfo(timezone_name)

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
        latest_image_at = await self._latest_image_time(tenant_key)
        facts["latest_image_at"] = _stringify_time(latest_image_at)
        facts["has_fresh_image_today"] = self._is_today(latest_image_at)

        image_task = await self._latest_task(tenant_key, MojingTaskType.IMAGE_ANALYSIS)
        image_status = _status_of(image_task)
        facts["image_analysis_status"] = image_status
        facts["image_analysis_task_id"] = image_task.get("task_id") if image_task else None

        deep_task = await self._latest_task(tenant_key, MojingTaskType.DEEP_RESEARCH)
        deep_status = _status_of(deep_task)
        facts["deep_report_task_status"] = deep_status
        facts["deep_report_task_id"] = deep_task.get("task_id") if deep_task else None

        user_md = await self._user_md(tenant_key)
        facts["has_learned_skin_profile"] = _has_learned_skin_profile(user_md)

        user_meta = await self._user_md_metadata(tenant_key)
        facts["user_md_updated_at"] = user_meta.get("updated_at") if user_meta else None
        facts["user_md_content_hash"] = user_meta.get("content_hash") if user_meta else None

        latest_report = await self._latest_deep_report(tenant_key)
        facts["latest_deep_report_at"] = _report_time(latest_report)
        facts["latest_deep_report_id"] = latest_report.get("report_id") if latest_report else None
        facts["user_md_updated_after_latest_report"] = _is_after(
            facts.get("user_md_updated_at"),
            facts.get("latest_deep_report_at"),
        )

        if deep_status in _ACTIVE_STATUSES:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="deep_report_running",
                phase="in_progress",
                message_focus="深度分析报告已经在生成中，请告诉用户不用重复触发，引导她稍后去报告页或深度报告会话查看。",
                facts=facts,
            )

        if latest_image_at is None and self._image_repo is not None:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="need_photo",
                phase="prerequisite_missing",
                message_focus="当前还没有皮肤照片，请先温柔引导用户上传一张清晰正脸照，等基础分析完成后再生成深度分析报告。",
                facts=facts,
            )

        if image_status in _ACTIVE_STATUSES:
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

        if image_status == "failed":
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

    async def _latest_image_time(self, tenant_key: str) -> datetime | None:
        if self._image_repo is None:
            return None
        return await self._image_repo.get_latest_time(tenant_key)

    async def _latest_task(self, tenant_key: str, task_type: str) -> dict[str, Any] | None:
        if self._runtime_task_repo is None:
            return None
        return await self._runtime_task_repo.find_latest_task_for(
            tenant_key=tenant_key,
            task_type=str(task_type),
        )

    async def _user_md(self, tenant_key: str) -> str:
        if self._document_repo is None:
            return ""
        return await self._document_repo.get(tenant_key, "USER.md") or ""

    async def _user_md_metadata(self, tenant_key: str) -> dict[str, Any] | None:
        if self._document_repo is None or not hasattr(self._document_repo, "get_metadata"):
            return None
        return await self._document_repo.get_metadata(tenant_key, "USER.md")

    async def _latest_deep_report(self, tenant_key: str) -> dict[str, Any] | None:
        if self._deep_report_repo is None:
            return None
        return await self._deep_report_repo.find_latest(tenant_key)

    def _is_today(self, value: Any) -> bool:
        dt = _parse_time(value)
        if dt is None:
            return False
        return dt.astimezone(self._tz).date() == datetime.now(self._tz).date()


def _has_learned_skin_profile(content: str) -> bool:
    text = str(content or "")
    idx = text.find(_LEARNED_SKIN_PROFILE_HEADING)
    if idx < 0:
        return False
    body = text[idx + len(_LEARNED_SKIN_PROFILE_HEADING):]
    next_heading = body.find("\n## ")
    if next_heading >= 0:
        body = body[:next_heading]
    return bool(body.strip())


def _status_of(task: dict[str, Any] | None) -> str:
    return str((task or {}).get("status") or "").strip().lower()


def _report_time(report: dict[str, Any] | None) -> str | None:
    if not report:
        return None
    return _stringify_time(report.get("create_time") or report.get("update_time"))


def _stringify_time(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = str(value or "").strip()
    return text or None


def _is_after(left: Any, right: Any) -> bool:
    left_dt = _parse_time(left)
    right_dt = _parse_time(right)
    if left_dt is None or right_dt is None:
        return False
    return left_dt > right_dt


def _parse_time(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        dt = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if dt is None:
            try:
                dt = datetime.fromisoformat(text)
            except ValueError:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt
