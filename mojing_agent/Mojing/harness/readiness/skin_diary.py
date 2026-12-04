from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from Mojing.harness.readiness.base import (
    ACTIVE_STATUSES,
    CapabilityDecision,
    status_of,
)
from Mojing.runtime.task_types import MojingTaskType
from Mojing.services.skin_diary import DiaryQueryError
from Mojing.utils.skin_diary_time import (
    DIARY_SLOT_MIDDAY,
    resolve_skin_diary_generation_window,
)

if TYPE_CHECKING:
    from Mojing.services.skin_diary import SkinDiaryServiceClient
    from Mojing.services.skin_processor import SkinProcessorProfileService
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.postgres_runtime_task_repo import PostgresRuntimeTaskRepository as RuntimeTaskRepository


class SkinDiaryGenerationReadiness:

    def __init__(
        self,
        *,
        document_repo: DocumentRepository | None = None,
        skin_profile_repo: SkinProcessorProfileService | None = None,
        skin_diary_service: SkinDiaryServiceClient | None = None,
        runtime_task_repo: RuntimeTaskRepository | None = None,
        image_analysis_readiness: Any | None = None,
        now_fn: Any | None = None,
    ) -> None:
        del document_repo, skin_profile_repo
        self._skin_diary_service = skin_diary_service
        self._runtime_task_repo = runtime_task_repo
        self._image_analysis_readiness = image_analysis_readiness
        self._now_fn = now_fn

    async def check_skin_diary_handoff(self, tenant_key: str) -> CapabilityDecision:
        tenant_key = str(tenant_key or "").strip()
        facts: dict[str, Any] = {"tenant_key": tenant_key}

        if not tenant_key or tenant_key == "__default__":
            return CapabilityDecision(
                allowed=False,
                capability="skin_diary_handoff",
                reason="missing_context",
                phase="blocked",
                message_focus="当前缺少用户上下文，无法生成肌肤日记。",
                facts=facts,
            )

        return await self._check_image_analysis_history(
            tenant_key,
            capability="skin_diary_handoff",
            facts=facts,
        )

    async def check_generate_skin_diary(
        self,
        tenant_key: str,
        *,
        generation_input: dict[str, Any] | None = None,
    ) -> CapabilityDecision:
        tenant_key = str(tenant_key or "").strip()
        generation_input = dict(generation_input or {})
        generation_reason = str(
            generation_input.get("regeneration_reason") or ""
        ).strip()
        facts: dict[str, Any] = {
            "tenant_key": tenant_key,
            "generation_reason": generation_reason,
        }

        if not tenant_key or tenant_key == "__default__":
            return CapabilityDecision(
                allowed=False,
                capability="skin_diary_generation",
                reason="missing_context",
                phase="blocked",
                message_focus="当前缺少用户上下文，先不要生成新版肌肤日记。",
                facts=facts,
            )

        task = await self._latest_task(tenant_key)
        task_status = status_of(task)
        facts["skin_diary_task_status"] = task_status
        facts["skin_diary_task_id"] = task.get("task_id") if task else None
        if task_status in ACTIVE_STATUSES:
            return CapabilityDecision(
                allowed=False,
                capability="skin_diary_generation",
                reason="skin_diary_generation_running",
                phase="in_progress",
                message_focus=(
                    "新版肌肤日记已经在生成中，不要重复触发。"
                    "请告诉用户正在处理，可以先继续聊当前关注。"
                ),
                facts=facts,
            )

        image_decision = await self._check_image_analysis_history(
            tenant_key,
            capability="skin_diary_generation",
            facts=facts,
        )
        if not image_decision.allowed:
            return image_decision

        now = self._now()
        window = resolve_skin_diary_generation_window(now)
        facts["business_date"] = (
            window.business_date.isoformat() if window.business_date else ""
        )
        facts["diary_slot"] = window.diary_slot or ""
        facts["auto_window"] = window.should_consider
        facts["local_time"] = window.local_time.strftime("%Y-%m-%d %H:%M:%S")

        has_business_date_result = False
        has_slot_result = False
        try:
            latest_result = await self._latest_skin_diary_result(tenant_key)
        except DiaryQueryError:
            return CapabilityDecision(
                allowed=False,
                capability="skin_diary_generation",
                reason="diary_query_failed",
                phase="blocked",
                message_focus=(
                    "肌肤日记查询失败。不要说今天没有日记，也不要开始生成，请让用户稍后再试。"
                ),
                facts=facts,
            )
        if window.business_date is not None and latest_result is not None:
            result_date = str(latest_result.get("diary_date") or "").strip()
            result_slot = str(latest_result.get("diary_slot") or "").strip()
            has_business_date_result = result_date == window.business_date.isoformat()
            has_slot_result = (
                has_business_date_result
                and bool(window.diary_slot)
                and result_slot == window.diary_slot
            )
        facts["has_business_date_result"] = has_business_date_result
        facts["has_slot_result"] = has_slot_result

        if (
            _already_has_relevant_result(
                diary_slot=window.diary_slot,
                has_business_date_result=has_business_date_result,
                has_slot_result=has_slot_result,
            )
            and not generation_reason
        ):
            return CapabilityDecision(
                allowed=False,
                capability="skin_diary_generation",
                reason="existing_diary_requires_refresh_intent",
                phase="already_available",
                message_focus=(
                    "当前业务日期已经有肌肤日记。请先基于已有日记回答用户；"
                    "只有用户明确要求刷新、重新生成、再来一版，或确认把新关注纳入新版时，"
                    "才调用 generate_skin_diary，并填写 regeneration_reason。"
                ),
                facts=facts,
            )

        return CapabilityDecision(
            allowed=True,
            capability="skin_diary_generation",
            reason="ready",
            phase="ready",
            message_focus="肌肤日记生成前置条件已满足，可以触发。",
            facts=facts,
        )

    async def _latest_task(self, tenant_key: str) -> dict[str, Any] | None:
        if self._runtime_task_repo is None:
            return None
        return await self._runtime_task_repo.find_latest_task_for(
            tenant_key=tenant_key,
            task_type=MojingTaskType.SKIN_DIARY_GENERATION,
        )

    async def _latest_succeeded_task(self, tenant_key: str) -> dict[str, Any] | None:
        if self._runtime_task_repo is None:
            return None
        finder = getattr(
            self._runtime_task_repo, "find_latest_succeeded_task_for", None
        )
        if not callable(finder):
            return None
        return await finder(
            tenant_key=tenant_key,
            task_type=MojingTaskType.SKIN_DIARY_GENERATION,
        )

    async def _latest_skin_diary_result(self, tenant_key: str) -> dict[str, Any] | None:
        if self._skin_diary_service is None:
            return None
        task = await self._latest_succeeded_task(tenant_key)
        if task is None:
            return None
        return await self._skin_diary_service.get_latest_result_for_task(
            task, tenant_key=tenant_key
        )

    async def _check_image_analysis_history(
        self,
        tenant_key: str,
        *,
        capability: str,
        facts: dict[str, Any],
    ) -> CapabilityDecision:
        has_succeeded_image_analysis = await self._has_succeeded_image_analysis(
            tenant_key
        )
        facts["has_succeeded_image_analysis"] = has_succeeded_image_analysis
        if not has_succeeded_image_analysis:
            if self._image_analysis_readiness is not None:
                img_status = await self._image_analysis_readiness.get_latest_status(
                    tenant_key
                )
                facts["image_analysis_phase"] = img_status.phase
                facts["has_fresh_image_today"] = bool(img_status.has_fresh_image_today)
                if img_status.phase in ("running", "queued", "wait_external"):
                    return CapabilityDecision(
                        allowed=False,
                        capability=capability,
                        reason="image_analysis_in_progress",
                        phase="in_progress",
                        message_focus=(
                            "今天的照片正在进行测肤分析，等测肤完成后才能生成今日肌肤日记；"
                            "不要让用户重新拍照，也不要说今天没有照片。"
                        ),
                        facts=facts,
                    )
                if img_status.has_fresh_image_today:
                    return CapabilityDecision(
                        allowed=False,
                        capability=capability,
                        reason="need_analyze_image_first",
                        phase="need_analyze_image",
                        message_focus=(
                            "用户今天已经发来照片，但尚未完成测肤分析。"
                            "请先调用 `analyze_image` 对这张照片做测肤分析，测完后再生成今日肌肤日记；"
                            "不要让用户重新拍照。"
                        ),
                        facts=facts,
                    )
            return CapabilityDecision(
                allowed=False,
                capability=capability,
                reason="missing_image_analysis",
                phase="blocked",
                message_focus=(
                    "今天还没有可用的清晰正脸测肤照，还不能生成今日肌肤日记。"
                    "先拍一张光线充足的清晰正脸照发给我，测完肤况后我再帮你生成今天的肌肤日记。"
                ),
                facts=facts,
            )
        return CapabilityDecision(
            allowed=True,
            capability=capability,
            reason="ready",
            phase="ready",
            message_focus="肌肤日记图片分析前置条件已满足。",
            facts=facts,
        )

    async def _has_succeeded_image_analysis(self, tenant_key: str) -> bool:
        if self._runtime_task_repo is None:
            return True
        from zoneinfo import ZoneInfo

        from Mojing.harness.readiness.base import parse_time

        tz = ZoneInfo("Asia/Shanghai")
        today_local = (self._now() or datetime.now(tz)).astimezone(tz).date()

        finder = getattr(
            self._runtime_task_repo, "find_latest_succeeded_task_for", None
        )
        if callable(finder):
            latest_img_task = await finder(
                tenant_key=tenant_key,
                task_type=MojingTaskType.IMAGE_ANALYSIS,
            )
            if isinstance(latest_img_task, dict):
                ts = parse_time(
                    latest_img_task.get("updated_at")
                    or latest_img_task.get("created_at")
                )
                if ts is None or ts.astimezone(tz).date() == today_local:
                    return True
        else:
            checker = getattr(self._runtime_task_repo, "has_succeeded_task_for", None)
            if callable(checker):
                found = bool(
                    await checker(
                        tenant_key=tenant_key,
                        task_type=MojingTaskType.IMAGE_ANALYSIS,
                    )
                )
                if found:
                    return True
        from Mojing.services._pg_helpers import is_uuid

        db = getattr(self._runtime_task_repo, "_db", None)
        if db is None or not hasattr(db, "acquire") or not is_uuid(tenant_key):
            return False
        try:
            async with db.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT 1
                    FROM backend.skin_analyses
                    WHERE user_id = $1::uuid
                      AND deleted = FALSE
                      AND (created_at AT TIME ZONE 'Asia/Shanghai')::date = (NOW() AT TIME ZONE 'Asia/Shanghai')::date
                      AND COALESCE(payload_json::text, '') NOT LIKE '%未检测到面部%'
                      AND COALESCE(payload_json::text, '') NOT LIKE '%非面部自拍%'
                    LIMIT 1
                    """,
                    tenant_key,
                )
            return row is not None
        except Exception as exc:
            logger.warning("skin_diary readiness DB query failed: {}", exc)
            return False

    def _now(self) -> datetime | None:
        if self._now_fn is None:
            return None
        return self._now_fn()


def _already_has_relevant_result(
    *,
    diary_slot: str | None,
    has_business_date_result: bool,
    has_slot_result: bool,
) -> bool:
    if diary_slot == DIARY_SLOT_MIDDAY:
        return has_business_date_result
    return has_slot_result
