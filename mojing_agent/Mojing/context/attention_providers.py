from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from loguru import logger

from Mojing.context.assembler import estimate_message_tokens
from Mojing.context.types import (
    AttentionPacket,
    ContextBuildContext,
    ContextSection,
)
from Mojing.harness.readiness.base import normalize_status
from Mojing.llm.messages import UserMessage
from Mojing.runtime.task_types import MojingTaskType
from Mojing.utils.image_quality import image_unusable as _image_unusable

LONG_TEXT_UPLOAD_HINT_CHARS = 1200
LONG_TEXT_UPLOAD_HINT_TOKENS = 600

if TYPE_CHECKING:
    from Mojing.harness.readiness.deep_report import DeepReportReadiness
    from Mojing.services.skincare_cabinet import SkincareCabinetServiceClient
    from Mojing.storage.postgres_completion_event_repo import (
        PostgresCompletionEventRepository as CompletionEventRepository,
    )
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.postgres_runtime_task_repo import PostgresRuntimeTaskRepository as RuntimeTaskRepository


DocumentFormatter = Callable[[str], str]


@dataclass(slots=True)
class SelfieAgeAttentionProvider:

    image_repo: ImageRepository
    stale_after_hours: int = 8
    runtime_task_repo: RuntimeTaskRepository | None = None
    document_repo: Any | None = None
    skin_profile_repo: Any | None = None
    image_analysis_readiness: Any | None = None
    source: str = "selfie_age"
    priority: int = 18
    placement: str = "before_last_user"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        if bool(ctx.metadata.get("image_just_uploaded")):
            return [
                AttentionPacket(
                    content=(
                        "【测肤状态】本轮刚上传新图片，基础测肤尚未完成（如需测肤先调 analyze_image，请勿同轮调用 deep_research 或 generate_skin_diary）。"
                    ),
                    source=self.source,
                    priority=self.priority,
                    lifetime="one_turn",
                    placement=self.placement,
                )
            ]

        readiness = self.image_analysis_readiness
        if readiness is None and self.runtime_task_repo is not None:
            from Mojing.harness.readiness import ImageAnalysisReadiness

            readiness = ImageAnalysisReadiness(
                image_repo=self.image_repo,
                document_repo=self.document_repo,
                runtime_task_repo=self.runtime_task_repo,
                skin_profile_repo=self.skin_profile_repo,
            )

        if readiness is not None:
            note = await _selfie_readiness_note(
                readiness,
                ctx.tenant_key,
                stale_after_hours=self.stale_after_hours,
            )
        else:
            note = await _selfie_age_note(
                self.image_repo,
                ctx.tenant_key,
                stale_after_hours=self.stale_after_hours,
            )
        if not note:
            return []
        return [
            AttentionPacket(
                content=note,
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
            )
        ]


@dataclass(slots=True)
class ImageUploadAttentionProvider:

    source: str = "image_upload_state"
    priority: int = 10
    placement: str = "before_last_user"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        if not bool(ctx.metadata.get("image_just_uploaded")):
            return []
        return [
            AttentionPacket(
                content="【本轮图片状态】本轮附带新上传图片（请按画面实际类型分流处理）。",
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
            )
        ]


@dataclass(slots=True)
class LongTextUploadAttentionProvider:

    char_threshold: int = LONG_TEXT_UPLOAD_HINT_CHARS
    token_threshold: int = LONG_TEXT_UPLOAD_HINT_TOKENS
    source: str = "long_text_upload_hint"
    priority: int = 80
    placement: str = "before_last_user"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        query = str(ctx.query or "").strip()
        if not query:
            return []
        est_tokens = estimate_message_tokens(UserMessage(content=query))
        if len(query) < self.char_threshold and est_tokens < self.token_threshold:
            return []
        return [
            AttentionPacket(
                content=(
                    f"【长文本提示】本轮输入约 {len(query)} 字（{est_tokens} tokens），本轮窗口完整可见请详尽解答；"
                    "结尾简短提示可通过「个人文档上传」（/agent/personal-docs/upload）归档原件以便跨天精准检索。"
                ),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
            )
        ]


async def _retire_stale_completion_event(
    repo: CompletionEventRepository | None,
    event: dict[str, Any] | None,
) -> None:
    if repo is None or not isinstance(event, dict):
        return
    event_id = str(event.get("event_id") or "").strip()
    mark_fn = getattr(repo, "mark_consumed_by_provider", None)
    if not event_id or not callable(mark_fn):
        return
    try:
        await mark_fn(event_id=event_id)
    except Exception as exc:
        logger.warning(
            "retire stale completion event failed event_id={}: {}", event_id, exc
        )


@dataclass(slots=True)
class SkinDiaryCompletionAttentionProvider:

    runtime_task_repo: RuntimeTaskRepository
    emission_state: dict[str, Any]
    completion_event_repo: CompletionEventRepository | None = None
    source: str = "skin_diary_completion_state"
    priority: int = 19
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        tenant_key = str(ctx.tenant_key or "").strip()
        if not tenant_key:
            return []

        if self.completion_event_repo is not None:
            session_key = str(ctx.metadata.get("session_key") or "")
            for _ in range(5):
                event = await self._pending_completion_event(
                    tenant_key=tenant_key,
                    session_key=session_key,
                )
                if not event:
                    return []
                latest = await self._task_by_event(event)
                if not latest or not _is_same_shanghai_day(
                    latest.get("completed_at")
                    or latest.get("updated_at")
                    or event.get("created_at")
                ):
                    await _retire_stale_completion_event(
                        self.completion_event_repo, event
                    )
                    continue
                status = normalize_status(latest.get("status"))
                if status != "succeeded" and not _is_final_failed_outcome(
                    latest, status
                ):
                    await _retire_stale_completion_event(
                        self.completion_event_repo, event
                    )
                    continue
                return [
                    AttentionPacket(
                        content=_skin_diary_outcome_content(latest, status),
                        source=self.source,
                        priority=self.priority,
                        lifetime="one_turn",
                        placement=self.placement,
                        metadata={
                            "event_id": str(event.get("event_id") or ""),
                            "task_id": str(latest.get("task_id") or ""),
                            "status": status,
                        },
                    )
                ]
            return []

        latest = await self._latest_skin_diary_generation_task(tenant_key)
        if not latest:
            self._clear_state(tenant_key)
            return []
        if not _is_same_shanghai_day(
            latest.get("completed_at") or latest.get("updated_at")
        ):
            self._clear_state(tenant_key)
            return []

        status = normalize_status(latest.get("status"))
        if status != "succeeded" and not _is_final_failed_outcome(latest, status):
            self._clear_state(tenant_key)
            return []

        signature = ":".join(
            [
                str(latest.get("task_id") or ""),
                status,
                str(latest.get("completed_at") or latest.get("updated_at") or ""),
            ]
        )
        if not self._should_emit(tenant_key, signature=signature):
            return []

        return [
            AttentionPacket(
                content=_skin_diary_outcome_content(latest, status),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={
                    "task_id": str(latest.get("task_id") or ""),
                    "status": status,
                },
            )
        ]

    async def _latest_skin_diary_generation_task(
        self, tenant_key: str
    ) -> dict[str, Any] | None:
        from Mojing.runtime.task_snapshot import current_turn_task_snapshot

        snap = current_turn_task_snapshot(tenant_key)
        if snap is not None:
            t = snap.latest_task(MojingTaskType.SKIN_DIARY_GENERATION)
            if t is not None:
                return t
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.SKIN_DIARY_GENERATION,
            )
        except Exception as exc:
            logger.warning("SkinDiaryCompletionAttentionProvider latest task lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _pending_completion_event(
        self,
        *,
        tenant_key: str,
        session_key: str,
    ) -> dict[str, Any] | None:
        from Mojing.runtime.task_snapshot import current_turn_task_snapshot

        snap = current_turn_task_snapshot(tenant_key)
        if snap is not None:
            evt = snap.oldest_pending_event(
                activation_kinds=(
                    "skin_diary_completion",
                    "skin_diary_generation_failure",
                ),
                session_key=session_key or None,
            )
            if evt is not None:
                return evt
        if self.completion_event_repo is None:
            return None
        try:
            return await self.completion_event_repo.find_oldest_pending(
                tenant_key=tenant_key,
                session_key=session_key or None,
                activation_kinds=(
                    "skin_diary_completion",
                    "skin_diary_generation_failure",
                ),
            )
        except Exception as exc:
            logger.warning("SkinDiaryCompletionAttentionProvider pending event lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _task_by_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        task_id = str(event.get("task_id") or "").strip()
        if not task_id:
            return None
        try:
            task = await self.runtime_task_repo.get(task_id)
        except Exception as exc:
            logger.warning("SkinDiaryCompletionAttentionProvider task_by_event lookup failed task_id={}: {}", task_id, exc)
            return None
        return _task_record_to_dict(task)

    def _should_emit(self, tenant_key: str, *, signature: str) -> bool:
        key = f"{tenant_key}:{self.source}:signature"
        previous = self.emission_state.get(key)
        if previous != signature:
            self.emission_state[key] = signature
            return True
        return False

    def _clear_state(self, tenant_key: str) -> None:
        self.emission_state.pop(f"{tenant_key}:{self.source}:signature", None)


@dataclass(slots=True)
class ImageAnalysisCompletionAttentionProvider:

    runtime_task_repo: RuntimeTaskRepository
    emission_state: dict[str, Any]
    completion_event_repo: CompletionEventRepository | None = None
    source: str = "image_analysis_completion_state"
    priority: int = 19
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        tenant_key = str(ctx.tenant_key or "").strip()
        if not tenant_key:
            return []

        if self.completion_event_repo is not None:
            session_key = str(ctx.metadata.get("session_key") or "")
            for _ in range(5):
                event = await self._pending_completion_event(
                    tenant_key=tenant_key,
                    session_key=session_key,
                )
                if not event:
                    return []
                latest = await self._task_by_event(event)
                if not latest or not _is_same_shanghai_day(
                    latest.get("completed_at")
                    or latest.get("updated_at")
                    or event.get("created_at")
                ):
                    await _retire_stale_completion_event(
                        self.completion_event_repo, event
                    )
                    continue
                status = normalize_status(latest.get("status"))
                if status != "succeeded":
                    await _retire_stale_completion_event(
                        self.completion_event_repo, event
                    )
                    continue
                return [
                    AttentionPacket(
                        content=_image_analysis_completion_content(latest),
                        source=self.source,
                        priority=self.priority,
                        lifetime="one_turn",
                        placement=self.placement,
                        metadata={
                            "event_id": str(event.get("event_id") or ""),
                            "task_id": str(latest.get("task_id") or ""),
                            "status": status,
                        },
                    )
                ]
            return []

        latest = await self._latest_image_analysis_task(tenant_key)
        if not latest or not _is_same_shanghai_day(
            latest.get("completed_at") or latest.get("updated_at")
        ):
            self._clear_state(tenant_key)
            return []

        status = normalize_status(latest.get("status"))
        if status != "succeeded":
            self._clear_state(tenant_key)
            return []

        signature = ":".join(
            [
                str(latest.get("task_id") or ""),
                status,
                str(latest.get("completed_at") or latest.get("updated_at") or ""),
            ]
        )
        if not self._should_emit(tenant_key, signature=signature):
            return []

        return [
            AttentionPacket(
                content=_image_analysis_completion_content(latest),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={
                    "task_id": str(latest.get("task_id") or ""),
                    "status": status,
                },
            )
        ]

    async def _latest_image_analysis_task(
        self, tenant_key: str
    ) -> dict[str, Any] | None:
        from Mojing.runtime.task_snapshot import current_turn_task_snapshot

        snap = current_turn_task_snapshot(tenant_key)
        if snap is not None:
            t = snap.latest_task(MojingTaskType.IMAGE_ANALYSIS)
            if t is not None:
                return t
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.IMAGE_ANALYSIS,
            )
        except Exception as exc:
            logger.warning("{} latest image_analysis task lookup failed tenant={}: {}", self.__class__.__name__, tenant_key, exc)
            return None

    async def _pending_completion_event(
        self,
        *,
        tenant_key: str,
        session_key: str,
    ) -> dict[str, Any] | None:
        from Mojing.runtime.task_snapshot import current_turn_task_snapshot

        snap = current_turn_task_snapshot(tenant_key)
        if snap is not None:
            evt = snap.oldest_pending_event(
                activation_kinds=("image_analysis_completion",),
                session_key=session_key or None,
            )
            if evt is not None:
                return evt
        if self.completion_event_repo is None:
            return None
        try:
            return await self.completion_event_repo.find_oldest_pending(
                tenant_key=tenant_key,
                session_key=session_key or None,
                activation_kinds=("image_analysis_completion",),
            )
        except Exception as exc:
            logger.warning("ImageAnalysisCompletionAttentionProvider pending event lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _task_by_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        task_id = str(event.get("task_id") or "").strip()
        if not task_id:
            return None
        try:
            task = await self.runtime_task_repo.get(task_id)
        except Exception as exc:
            logger.warning("ImageAnalysisCompletionAttentionProvider task_by_event lookup failed task_id={}: {}", task_id, exc)
            return None
        return _task_record_to_dict(task)

    def _should_emit(self, tenant_key: str, *, signature: str) -> bool:
        key = f"{tenant_key}:{self.source}:signature"
        previous = self.emission_state.get(key)
        if previous != signature:
            self.emission_state[key] = signature
            return True
        return False

    def _clear_state(self, tenant_key: str) -> None:
        self.emission_state.pop(f"{tenant_key}:{self.source}:signature", None)


@dataclass(slots=True)
class ImageAnalysisFailureAttentionProvider:

    runtime_task_repo: RuntimeTaskRepository
    emission_state: dict[str, Any]
    completion_event_repo: CompletionEventRepository | None = None
    source: str = "image_analysis_failure_state"
    priority: int = 19
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        tenant_key = str(ctx.tenant_key or "").strip()
        if not tenant_key:
            return []

        if self.completion_event_repo is not None:
            session_key = str(ctx.metadata.get("session_key") or "")
            for _ in range(5):
                event = await self._pending_completion_event(
                    tenant_key=tenant_key,
                    session_key=session_key,
                )
                if not event:
                    return []
                latest = await self._task_by_event(event)
                if not latest or not _is_same_shanghai_day(
                    latest.get("completed_at")
                    or latest.get("updated_at")
                    or event.get("created_at")
                ):
                    await _retire_stale_completion_event(
                        self.completion_event_repo, event
                    )
                    continue
                status = normalize_status(latest.get("status"))
                if not _is_final_failed_outcome(latest, status):
                    await _retire_stale_completion_event(
                        self.completion_event_repo, event
                    )
                    continue
                return [
                    AttentionPacket(
                        content=_image_analysis_failure_content(latest),
                        source=self.source,
                        priority=self.priority,
                        lifetime="one_turn",
                        placement=self.placement,
                        metadata={
                            "event_id": str(event.get("event_id") or ""),
                            "task_id": str(latest.get("task_id") or ""),
                            "status": status,
                        },
                    )
                ]
            return []

        latest = await self._latest_image_analysis_task(tenant_key)
        if not latest or not _is_same_shanghai_day(
            latest.get("completed_at") or latest.get("updated_at")
        ):
            self._clear_state(tenant_key)
            return []

        status = normalize_status(latest.get("status"))
        if not _is_final_failed_outcome(latest, status):
            self._clear_state(tenant_key)
            return []

        signature = ":".join(
            [
                str(latest.get("task_id") or ""),
                status,
                str(latest.get("completed_at") or latest.get("updated_at") or ""),
                str(latest.get("last_error") or "")[:120],
            ]
        )
        if not self._should_emit(tenant_key, signature=signature):
            return []

        return [
            AttentionPacket(
                content=_image_analysis_failure_content(latest),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={
                    "task_id": str(latest.get("task_id") or ""),
                    "status": status,
                },
            )
        ]

    async def _latest_image_analysis_task(
        self, tenant_key: str
    ) -> dict[str, Any] | None:
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.IMAGE_ANALYSIS,
            )
        except Exception as exc:
            logger.warning("ImageAnalysisFailureAttentionProvider latest task lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _pending_completion_event(
        self,
        *,
        tenant_key: str,
        session_key: str,
    ) -> dict[str, Any] | None:
        if self.completion_event_repo is None:
            return None
        try:
            return await self.completion_event_repo.find_oldest_pending(
                tenant_key=tenant_key,
                session_key=session_key or None,
                activation_kinds=("image_analysis_failure",),
            )
        except Exception as exc:
            logger.warning("ImageAnalysisFailureAttentionProvider pending event lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _task_by_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        task_id = str(event.get("task_id") or "").strip()
        if not task_id:
            return None
        try:
            task = await self.runtime_task_repo.get(task_id)
        except Exception as exc:
            logger.warning("ImageAnalysisFailureAttentionProvider task_by_event lookup failed task_id={}: {}", task_id, exc)
            return None
        return _task_record_to_dict(task)

    def _should_emit(self, tenant_key: str, *, signature: str) -> bool:
        key = f"{tenant_key}:{self.source}:signature"
        previous = self.emission_state.get(key)
        if previous != signature:
            self.emission_state[key] = signature
            return True
        return False

    def _clear_state(self, tenant_key: str) -> None:
        self.emission_state.pop(f"{tenant_key}:{self.source}:signature", None)


@dataclass(slots=True)
class DeepReportOutcomeAttentionProvider:

    runtime_task_repo: RuntimeTaskRepository
    emission_state: dict[str, Any]
    completion_event_repo: CompletionEventRepository | None = None
    source: str = "deep_report_outcome_state"
    priority: int = 19
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        tenant_key = str(ctx.tenant_key or "").strip()
        if not tenant_key:
            return []

        if self.completion_event_repo is not None:
            session_key = str(ctx.metadata.get("session_key") or "")
            for _ in range(5):
                event = await self._pending_completion_event(
                    tenant_key=tenant_key,
                    session_key=session_key,
                )
                if not event:
                    return []
                latest = await self._task_by_event(event)
                if not latest or not _is_same_shanghai_day(
                    latest.get("completed_at")
                    or latest.get("updated_at")
                    or event.get("created_at")
                ):
                    await _retire_stale_completion_event(
                        self.completion_event_repo, event
                    )
                    continue
                status = normalize_status(latest.get("status"))
                if status != "succeeded" and not _is_final_failed_outcome(
                    latest, status
                ):
                    await _retire_stale_completion_event(
                        self.completion_event_repo, event
                    )
                    continue
                return [
                    AttentionPacket(
                        content=_deep_report_outcome_content(latest, status),
                        source=self.source,
                        priority=self.priority,
                        lifetime="one_turn",
                        placement=self.placement,
                        metadata={
                            "event_id": str(event.get("event_id") or ""),
                            "task_id": str(latest.get("task_id") or ""),
                            "status": status,
                        },
                    )
                ]
            return []

        latest = await self._latest_deep_report_task(tenant_key)
        if not latest or not _is_same_shanghai_day(
            latest.get("completed_at") or latest.get("updated_at")
        ):
            self._clear_state(tenant_key)
            return []

        status = normalize_status(latest.get("status"))
        if status != "succeeded" and not _is_final_failed_outcome(latest, status):
            self._clear_state(tenant_key)
            return []

        signature = ":".join(
            [
                str(latest.get("task_id") or ""),
                status,
                str(latest.get("completed_at") or latest.get("updated_at") or ""),
                str(latest.get("last_error") or "")[:120],
            ]
        )
        if not self._should_emit(tenant_key, signature=signature):
            return []

        return [
            AttentionPacket(
                content=_deep_report_outcome_content(latest, status),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={
                    "task_id": str(latest.get("task_id") or ""),
                    "status": status,
                },
            )
        ]

    async def _latest_deep_report_task(self, tenant_key: str) -> dict[str, Any] | None:
        from Mojing.runtime.task_snapshot import current_turn_task_snapshot

        snap = current_turn_task_snapshot(tenant_key)
        if snap is not None:
            t = snap.latest_task(MojingTaskType.DEEP_RESEARCH)
            if t is not None:
                return t
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.DEEP_RESEARCH,
            )
        except Exception as exc:
            logger.warning("DeepReportOutcomeAttentionProvider latest task lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _pending_completion_event(
        self,
        *,
        tenant_key: str,
        session_key: str,
    ) -> dict[str, Any] | None:
        from Mojing.runtime.task_snapshot import current_turn_task_snapshot

        snap = current_turn_task_snapshot(tenant_key)
        if snap is not None:
            evt = snap.oldest_pending_event(
                activation_kinds=("deep_report_completion", "deep_research_failure"),
                session_key=session_key or None,
            )
            if evt is not None:
                return evt
        if self.completion_event_repo is None:
            return None
        try:
            return await self.completion_event_repo.find_oldest_pending(
                tenant_key=tenant_key,
                session_key=session_key or None,
                activation_kinds=("deep_report_completion", "deep_research_failure"),
            )
        except Exception as exc:
            logger.warning("DeepReportOutcomeAttentionProvider pending event lookup failed tenant={}: {}", tenant_key, exc)
            return None

    async def _task_by_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        task_id = str(event.get("task_id") or "").strip()
        if not task_id:
            return None
        try:
            task = await self.runtime_task_repo.get(task_id)
        except Exception as exc:
            logger.warning("DeepReportOutcomeAttentionProvider task_by_event lookup failed task_id={}: {}", task_id, exc)
            return None
        return _task_record_to_dict(task)

    def _should_emit(self, tenant_key: str, *, signature: str) -> bool:
        key = f"{tenant_key}:{self.source}:signature"
        previous = self.emission_state.get(key)
        if previous != signature:
            self.emission_state[key] = signature
            return True
        return False

    def _clear_state(self, tenant_key: str) -> None:
        self.emission_state.pop(f"{tenant_key}:{self.source}:signature", None)


def _is_same_shanghai_day(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return True
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return True
    elif isinstance(value, datetime):
        dt = value
    else:
        return True
    sh_tz = ZoneInfo("Asia/Shanghai")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(sh_tz).date() == datetime.now(sh_tz).date()


def _skin_diary_outcome_content(task: dict[str, Any], status: str) -> str:
    if status == "failed":
        error = str(task.get("last_error") or "").strip()
        suffix = f"（原因：{error[:120]}）" if error else ""
        return f"【肌肤日记失败状态】最近一次肌肤日记生成失败{suffix}；仅同步此状态并可轻问是否重新生成。"
    return "【肌肤日记完成状态】最近一次肌肤日记已生成完成（可前往【肌肤日记】页查看，勿混报其他任务）。"


def _image_analysis_completion_content(task: dict[str, Any]) -> str:
    del task
    return "【图片分析完成状态】本次图片测肤已完成并同步肤况（仅同步此状态，勿混报其他任务）。"


def _image_analysis_failure_content(task: dict[str, Any]) -> str:
    error = str(task.get("last_error") or "").strip()
    if _image_unusable(error):
        return "【图片分析失败状态】照片清晰度不足未能完成检测（肌肤日记也没有生成），请引导重拍光线充足的清晰正脸自拍。"
    suffix = f"（原因：{error[:120]}）" if error else ""
    return f"【图片分析失败状态】本次图片分析中断未出结果{suffix}；请如实说明并询问是否重试分析。"


def _deep_report_outcome_content(
    task: dict[str, Any],
    status: str,
) -> str:
    if status == "failed":
        error = str(task.get("last_error") or "").strip()
        suffix = f"（原因：{error[:120]}）" if error else ""
        return f"【深度分析报告失败状态】最近一次深度分析报告生成失败{suffix}；请如实说明并可轻问是否重新生成。"
    raw_time = str(task.get("completed_at") or task.get("updated_at") or "").strip()
    report_time = f"（时间：{raw_time}）" if raw_time else ""
    return f"【深度分析报告完成状态】最近一次深度分析报告已生成完成{report_time}，可前往「报告」页查看（勿重复触发）。"


def _is_final_failed_outcome(task: dict[str, Any], status: str) -> bool:
    if status != "failed":
        return False
    if str(task.get("summary") or "").strip() == "final_failure":
        return True
    try:
        attempt = int(task.get("attempt") or 0)
        max_attempts = int(task.get("max_attempts") or 0)
    except (TypeError, ValueError):
        return False
    return max_attempts > 0 and attempt + 1 >= max_attempts


def _task_record_to_dict(task: Any) -> dict[str, Any] | None:
    if task is None:
        return None
    if isinstance(task, dict):
        return task
    try:
        data = asdict(task)
    except TypeError:
        return None
    return data if isinstance(data, dict) else None


_DEEP_REPORT_TOOLS = ("deep_research",)
_DEEP_REPORT_BLOCKED_STATUSES = {"blocked", "deduped"}


@dataclass(slots=True)
class DeepReportGateAttentionProvider:

    tool_invocation_repo: Any
    readiness: DeepReportReadiness
    emission_state: dict[str, Any]
    source: str = "deep_report_gate_state"
    priority: int = 18
    placement: str = "after_history"
    max_emits_per_signature: int = 3

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        latest = await self._latest_invocation(ctx.tenant_key)
        if not latest:
            return []

        invocation_status = str(latest.get("status") or "").strip().lower()
        if invocation_status not in _DEEP_REPORT_BLOCKED_STATUSES:
            self._clear_state(ctx.tenant_key)
            return []

        payload = _parse_invocation_payload(latest.get("output_summary"))
        reason = str(payload.get("reason") or latest.get("last_error") or "").strip()
        current = await self.readiness.check_deep_report_handoff(ctx.tenant_key)
        signature = ":".join(
            [
                str(latest.get("invocation_id") or ""),
                invocation_status,
                reason,
                str(current.allowed),
                current.reason,
                current.phase,
            ]
        )
        if not self._should_emit(ctx.tenant_key, signature):
            return []

        previous_focus = str(payload.get("message_focus") or "").strip()
        base = (
            "【深度报告工具状态】上一次 deep_research 没有真正触发业务任务，"
            f"原因是 {reason or 'unknown'}。"
        )
        if current.allowed:
            content = (
                f"{base}"
                "现在前置条件已满足。"
                "如果用户仍在延续深度报告、报告进度或同一皮肤焦虑话题，本轮应重新调用 deep_research；"
                "不要只口头承诺“稍后/已经安排/会自动触发”。"
                "如果用户已经切到无关闲聊，不要主动拉回深度报告。"
            )
        else:
            current_focus = str(current.message_focus or "").strip()
            focus = current_focus or previous_focus
            content = (
                f"{base}{focus}请按当前状态自然说明，不要编造深度报告已经触发或生成。"
            )

        return [
            AttentionPacket(
                content=content,
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={
                    "invocation_id": str(latest.get("invocation_id") or ""),
                    "previous_status": invocation_status,
                    "previous_reason": reason,
                    "current_allowed": current.allowed,
                    "current_reason": current.reason,
                },
            )
        ]

    async def _latest_invocation(self, tenant_key: str) -> dict[str, Any] | None:
        finder = getattr(self.tool_invocation_repo, "find_latest_for_tools", None)
        if finder is None:
            return None
        try:
            return await finder(tenant_key=tenant_key, tool_names=_DEEP_REPORT_TOOLS)
        except Exception as exc:
            logger.warning("DeepReportGateAttentionProvider latest invocation lookup failed tenant={}: {}", tenant_key, exc)
            return None

    def _should_emit(self, tenant_key: str, signature: str) -> bool:
        key = f"{tenant_key}:{self.source}"
        signature_key = f"{key}:signature"
        count_key = f"{key}:count"
        previous = self.emission_state.get(signature_key)
        if previous != signature:
            self.emission_state[signature_key] = signature
            self.emission_state[count_key] = 1
            return True

        count = int(self.emission_state.get(count_key) or 0)
        if count >= max(1, int(self.max_emits_per_signature or 1)):
            return False
        self.emission_state[count_key] = count + 1
        return True

    def _clear_state(self, tenant_key: str) -> None:
        key = f"{tenant_key}:{self.source}"
        self.emission_state.pop(f"{key}:signature", None)
        self.emission_state.pop(f"{key}:count", None)


def _parse_invocation_payload(value: Any) -> dict[str, Any]:
    text = str(value or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.debug("Failed to parse invocation payload: {}", exc)
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def _selfie_readiness_note(
    readiness: Any,
    tenant_key: str,
    *,
    stale_after_hours: int = 8,
) -> str | None:
    from Mojing.harness.readiness.base import ACTIVE_STATUSES, normalize_status

    status = await readiness.get_latest_status(tenant_key)
    phase = normalize_status(getattr(status, "phase", ""))
    facts = dict(getattr(status, "facts", {}) or {})
    sync_status = normalize_status(facts.get("latest_profile_sync_status"))

    if phase in ACTIVE_STATUSES or sync_status in {"pending", "running", "syncing", "queued"}:
        return "【测肤状态】基础测肤正在处理中（请勿重复提交 analyze_image 或提前调用 deep_research / generate_skin_diary）。"

    if phase == "ready" and bool(getattr(status, "has_fresh_image_today", False)):
        return "【测肤状态】今日有效测肤已就绪（如用户明确要求可直接调用 generate_skin_diary 或 deep_research，无需重拍）。"

    if phase == "failed":
        return "【测肤状态】最近一次测肤失败无可用结果（如用户要求做报告或日记，请引导补拍清晰正脸照）。"

    if phase == "no_photo" or not getattr(status, "has_image", False):
        return "【测肤状态】今日尚无可用自拍测肤照（日常问答直答；如要求做报告或日记请直接引导先拍清晰正脸照，勿空跑生成工具）。"

    latest_job = getattr(status, "latest_job", None) or {}
    last_time = latest_job.get("created_at")
    age_text = "之前"
    if isinstance(last_time, datetime):
        sh_tz = timezone(timedelta(hours=8))
        now_sh = datetime.now(sh_tz)
        last_utc = last_time.replace(tzinfo=UTC) if last_time.tzinfo is None else last_time.astimezone(UTC)
        last_sh = last_utc.astimezone(sh_tz)
        cal_days = (now_sh.date() - last_sh.date()).days
        if cal_days <= 0:
            hours = max(0, int((now_sh - last_sh).total_seconds() // 3600))
            age_text = f"今日（约{hours}小时前）" if hours > 0 else "刚刚"
        elif cal_days == 1:
            age_text = "昨天"
        else:
            age_text = f"{cal_days}天前"

    return (
        f"【测肤状态】上次有效自拍是{age_text}，今日尚无新正脸照（如要求判断当下肤况或做报告/日记请先引导补拍；仅用户坚持用旧图时调 retrieve_evidence(route=historical_image)）。"
    )


async def _selfie_age_note(
    image_repo: ImageRepository,
    tenant_key: str,
    *,
    stale_after_hours: int = 8,
) -> str | None:
    last_time = await image_repo.get_latest_time(tenant_key)
    db = getattr(image_repo, "_db", None)
    if db is not None and hasattr(db, "acquire") and tenant_key:
        try:
            from Mojing.services._pg_helpers import is_uuid

            if is_uuid(tenant_key):
                async with db.acquire() as conn:
                    row = await conn.fetchrow(
                        """
                        SELECT GREATEST(
                            (SELECT MAX(created_at) FROM backend.skin_analyses
                             WHERE user_id = $1::uuid AND deleted = FALSE
                               AND COALESCE(payload_json::text, '') NOT LIKE '%未检测到面部%'
                               AND COALESCE(payload_json::text, '') NOT LIKE '%非面部自拍%'),
                            (SELECT MAX(created_at) FROM backend.media_assets
                             WHERE user_id = $1::uuid AND media_type = 'image'
                               AND source_type = 'device_capture' AND deleted = FALSE)
                        ) AS ts
                        """,
                        tenant_key,
                    )
                    fb_ts = row["ts"] if row else None
                    if isinstance(fb_ts, datetime):
                        if last_time is None:
                            last_time = fb_ts
                        else:
                            lt_cmp = (
                                last_time.replace(tzinfo=UTC)
                                if last_time.tzinfo is None
                                else last_time.astimezone(UTC)
                            )
                            fb_cmp = (
                                fb_ts.replace(tzinfo=UTC)
                                if fb_ts.tzinfo is None
                                else fb_ts.astimezone(UTC)
                            )
                            if fb_cmp > lt_cmp:
                                last_time = fb_ts
        except Exception as exc:
            logger.debug("selfie_age backend fallback lookup skipped: {}", exc)
    if last_time is None:
        return None

    now = datetime.now(UTC).replace(tzinfo=None)
    if last_time.tzinfo is not None:
        now = datetime.now(UTC)

    delta = (
        now - last_time.replace(tzinfo=None)
        if last_time.tzinfo is None
        else now - last_time
    )
    if delta < timedelta(hours=max(0, stale_after_hours)):
        return (
            "【自拍时效】用户今日已上传清晰自拍照片。"
            "若用户要求做肌肤日记或深度报告，直接调用 generate_skin_diary 或 deep_research 即可，"
            "不要再询问用户今天有没有拍自拍或要求重拍。"
        )

    days = delta.days
    hours = delta.seconds // 3600

    if days == 0:
        age = f"今日（约{hours}小时前）" if hours > 0 else "刚刚"
    elif days == 1:
        age = "昨天"
    else:
        age = f"{days}天前"

    return (
        "【自拍时效】"
        f"上次自拍是{age}。"
        "若用户要判断当前肤况、更新肌肤日记或生成/重生成深度报告，本轮没有新自拍时，先建议补一张当前清晰自拍。"
        "若用户明确不拍、选择沿用旧图，先调用 retrieve_evidence(route=historical_image) 拿到之前的图片证据，再继续处理。"
    )


