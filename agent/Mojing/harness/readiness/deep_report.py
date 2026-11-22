"""深度护肤报告能力的就绪状态检查与超时接管逻辑。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from Mojing.harness.readiness.base import (
    ACTIVE_STATUSES,
    CapabilityDecision,
    is_after,
    normalize_status,
    parse_time,
    status_of,
    stringify_time,
)
from Mojing.harness.readiness.image_analysis import (
    ImageAnalysisReadiness,
    MINOR_CONSENT_REQUIRED_MSG,
    is_minor_unauthorized,
)
from Mojing.runtime.task_types import MojingTaskType

if TYPE_CHECKING:
    from Mojing.services.skin_processor import SkinProcessorProfileService
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository


_REPORT_READY_IMAGE_PHASE = "ready"
_UNACCEPTED_GRACE = timedelta(minutes=10)
_PHOTO_FRESHNESS_WINDOW = timedelta(hours=24)
DEEP_RESEARCH_NOT_ACCEPTED = "DEEP_RESEARCH_NOT_ACCEPTED"


def _is_within_24h(value: Any) -> bool:
    dt = parse_time(value)
    if dt is None:
        return False
    return datetime.now(UTC) - dt <= _PHOTO_FRESHNESS_WINDOW


async def expire_unaccepted_deep_task(
    runtime_task_repo: RuntimeTaskRepository | None,
    task: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """当外部深度研究服务在宽限期内从未受理（accepted）任务时，将其标记为失败过期。

    一旦外部服务返回 accepted 或 progress 进度回调，任务生命周期即归外部服务接管；
    因此仅对超过宽限期且尚未产生任何 deepResearch 输出的任务执行本地超时过期。
    """
    if runtime_task_repo is None or not task or status_of(task) != "wait_external":
        return task
    output = task.get("output")
    if isinstance(output, dict) and output.get("deepResearch"):
        return task
    waiting_since = parse_time(task.get("updated_at") or task.get("created_at"))
    if waiting_since is None or datetime.now(UTC) - waiting_since < _UNACCEPTED_GRACE:
        return task
    task_id = str(task.get("task_id") or "").strip()
    if not task_id:
        return task
    error = f"{DEEP_RESEARCH_NOT_ACCEPTED}: external service never accepted the request"
    await runtime_task_repo.mark_failed(
        task_id, error, summary="deep research not accepted"
    )
    return {**task, "status": "failed", "last_error": error}


class DeepReportReadiness:
    """计算深度报告相关工具与子智能体的业务就绪状态。"""

    def __init__(
        self,
        *,
        document_repo: DocumentRepository | None = None,
        image_repo: ImageRepository | None = None,
        skin_profile_repo: SkinProcessorProfileService | None = None,
        image_analysis_readiness: ImageAnalysisReadiness | None = None,
        runtime_task_repo: RuntimeTaskRepository | None = None,
        timezone_name: str = "Asia/Shanghai",
    ) -> None:
        self._document_repo = document_repo
        self._image_analysis_readiness = (
            image_analysis_readiness
            or ImageAnalysisReadiness(
                image_repo=image_repo,
                document_repo=document_repo,
                runtime_task_repo=runtime_task_repo,
                skin_profile_repo=skin_profile_repo,
                timezone_name=timezone_name,
            )
        )
        self._runtime_task_repo = runtime_task_repo

    async def check_deep_report_handoff(self, tenant_key: str) -> CapabilityDecision:
        """校验主 Agent 当前是否允许将任务移交（handoff）至深度报告子智能体。"""
        return await self._check_deep_report(tenant_key, include_dispatch_running=True)

    async def check_deep_research_generation(
        self, tenant_key: str
    ) -> CapabilityDecision:
        """校验深度报告子智能体当前是否允许向外部深度研究服务提交生成任务。"""
        return await self._check_deep_report(tenant_key, include_dispatch_running=False)

    async def _check_deep_report(
        self,
        tenant_key: str,
        *,
        include_dispatch_running: bool,
    ) -> CapabilityDecision:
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
        user_md = ""
        if self._document_repo is not None and hasattr(self._document_repo, "get"):
            user_md = await self._document_repo.get(tenant_key, "USER.md") or ""
        elif hasattr(self._image_analysis_readiness, "_user_md"):
            user_md = await self._image_analysis_readiness._user_md(tenant_key)
        if is_minor_unauthorized(user_md):
            facts["is_minor_blocked"] = True
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="minor_consent_required",
                phase="blocked",
                message_focus=MINOR_CONSENT_REQUIRED_MSG,
                facts=facts,
            )
        image_analysis_status = await self._latest_image_analysis_status(tenant_key)
        if image_analysis_status is not None:
            facts.update(image_analysis_status.facts)

        latest_image_at = (image_analysis_status.latest_job or {}).get("created_at")
        facts["latest_image_at"] = stringify_time(latest_image_at)
        facts["has_fresh_image_today"] = image_analysis_status.has_fresh_image_today
        image_phase = _deep_report_image_phase(image_analysis_status)
        facts["image_analysis_phase"] = image_phase
        facts["latest_image_status"] = image_phase

        deep_task = await self._latest_task(tenant_key, MojingTaskType.DEEP_RESEARCH)
        deep_task = await expire_unaccepted_deep_task(
            self._runtime_task_repo, deep_task
        )
        deep_status = status_of(deep_task)
        facts["deep_report_task_status"] = deep_status
        facts["deep_report_task_id"] = deep_task.get("task_id") if deep_task else None
        dispatch_task = await self._latest_deep_report_dispatch(tenant_key)
        dispatch_status = status_of(dispatch_task)
        facts["deep_report_dispatch_status"] = dispatch_status
        facts["deep_report_dispatch_task_id"] = (
            dispatch_task.get("task_id") if dispatch_task else None
        )

        facts["has_learned_skin_profile"] = (
            image_analysis_status.has_learned_skin_profile
        )

        user_meta = await self._user_md_metadata(tenant_key)
        facts["user_md_updated_at"] = user_meta.get("updated_at") if user_meta else None
        facts["user_md_content_hash"] = (
            user_meta.get("content_hash") if user_meta else None
        )

        latest_report = await self._latest_deep_report(tenant_key)
        facts["latest_deep_report_at"] = _report_time(latest_report)
        facts["latest_deep_report_id"] = (
            latest_report.get("report_id") if latest_report else None
        )
        facts["user_md_updated_after_latest_report"] = is_after(
            facts.get("user_md_updated_at"),
            facts.get("latest_deep_report_at"),
        )

        if deep_status in ACTIVE_STATUSES:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="deep_report_running",
                phase=deep_status,
                message_focus=(
                    "已有深度分析报告任务正在处理中，不要重复触发。"
                    "请告诉用户报告还在处理，稍后去报告页或深度报告会话查看。"
                ),
                facts=facts,
            )
        if include_dispatch_running and dispatch_status in ACTIVE_STATUSES:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="deep_report_running",
                phase=dispatch_status,
                message_focus=(
                    "已有深度分析报告会话派发任务正在处理中，不要重复触发。"
                    "请告诉用户报告还在处理，稍后去报告页或深度报告会话查看。"
                ),
                facts=facts,
            )
        if image_phase in ACTIVE_STATUSES:
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="image_analysis_running",
                phase=image_phase,
                message_focus=(
                    "基础图片分析还在处理中，暂时不能生成深度报告。"
                    "先回应用户当前问题，再简短说明当前情况；"
                    "如果已答应生成，就说等分析完成后继续处理。"
                ),
                facts=facts,
            )

        within_24h = (
            _is_within_24h(latest_image_at)
            if latest_image_at is not None
            else bool(image_analysis_status.has_fresh_image_today)
        )
        facts["has_photo_within_24h"] = within_24h

        if image_phase not in (_REPORT_READY_IMAGE_PHASE, "asset_available") or (
            not within_24h and not facts["user_md_updated_after_latest_report"]
        ):
            is_stale = image_phase in (_REPORT_READY_IMAGE_PHASE, "asset_available")
            return CapabilityDecision(
                allowed=False,
                capability="deep_report",
                reason="need_fresh_photo",
                phase="stale" if is_stale else image_phase,
                message_focus=(
                    "生成深度报告需要使用 24 小时内拍摄的清晰正脸照。"
                    "当前没有 24 小时内的可用照片，请先重新拍一张清晰正脸照再生成，确保报告贴合你现在的肤况。"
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

    async def _latest_task(
        self, tenant_key: str, task_type: str
    ) -> dict[str, Any] | None:
        if self._runtime_task_repo is None:
            return None
        return await self._runtime_task_repo.find_latest_task_for(
            tenant_key=tenant_key,
            task_type=str(task_type),
        )

    async def _latest_deep_report_dispatch(
        self, tenant_key: str
    ) -> dict[str, Any] | None:
        if self._runtime_task_repo is None or not hasattr(
            self._runtime_task_repo, "find_latest_by_scope_key"
        ):
            return None
        session_key = f"deep_report:{tenant_key}"
        return await self._runtime_task_repo.find_latest_by_scope_key(
            tenant_key=tenant_key,
            task_type=str(MojingTaskType.SUBAGENT_DISPATCH),
            scope_key=f"{MojingTaskType.SUBAGENT_DISPATCH}:{session_key}",
        )

    async def _user_md_metadata(self, tenant_key: str) -> dict[str, Any] | None:
        if self._document_repo is None or not hasattr(
            self._document_repo, "get_metadata"
        ):
            return None
        return await self._document_repo.get_metadata(tenant_key, "USER.md")

    async def _latest_deep_report(
        self,
        tenant_key: str,
    ) -> dict[str, Any] | None:
        if self._runtime_task_repo is None:
            return None
        task = await self._runtime_task_repo.find_latest_succeeded_task_for(
            tenant_key=tenant_key,
            task_type=MojingTaskType.DEEP_RESEARCH,
        )
        if task is None:
            return None
        return {
            "report_id": task.get("business_ref_id") or task.get("task_id"),
            "create_time": task.get("completed_at")
            or task.get("updated_at")
            or task.get("created_at"),
        }


def _report_time(report: dict[str, Any] | None) -> str | None:
    if not report:
        return None
    return stringify_time(report.get("create_time") or report.get("update_time"))


def _deep_report_image_phase(status: Any) -> str:
    if status is None:
        return "no_photo"
    if not getattr(status, "has_image", False):
        return "no_photo"
    phase = normalize_status(getattr(status, "phase", ""))
    if phase in ACTIVE_STATUSES or phase in {
        "ready",
        "asset_available",
        "failed",
        "no_photo",
    }:
        return phase
    if phase in {
        "profile_available",
        "succeeded",
        "user_md_synced",
        "profile_sync_pending",
        "profile_sync_failed",
    }:
        return _REPORT_READY_IMAGE_PHASE
    latest_job = getattr(status, "latest_job", None) or {}
    raw = normalize_status(latest_job.get("status") or "stored") or "stored"
    if raw in ACTIVE_STATUSES:
        return raw
    if raw in {"succeeded", "profile_available", "user_md_synced"}:
        return _REPORT_READY_IMAGE_PHASE
    if raw in {"uploaded", "stored", "asset_available", "", "unknown"}:
        return "asset_available"
    if raw == "failed":
        return "failed"
    return raw
