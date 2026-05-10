"""Monitor triggered runtime tasks until their business result is visible."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

from loguru import logger

from Mojing.runtime.task_types import MojingTaskType
from Mojing.storage.deep_report_repo import DeepReportRepository
from Mojing.storage.image_repo import ImageRepository
from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
from Mojing.storage.skin_profile_repo import SkinProfileRepository


class TriggeredTaskMonitor:
    """Poll business tables and finalize runtime tasks that are in triggered state."""

    def __init__(
        self,
        *,
        runtime_task_repo: RuntimeTaskRepository,
        deep_report_repo: DeepReportRepository,
        skin_profile_repo: SkinProfileRepository,
        image_repo: ImageRepository | None = None,
        interval_s: float = 30.0,
        batch_size: int = 100,
        image_timeout_min: int = 5,
        deep_research_timeout_min: int = 30,
    ) -> None:
        self._runtime_task_repo = runtime_task_repo
        self._deep_report_repo = deep_report_repo
        self._skin_profile_repo = skin_profile_repo
        self._image_repo = image_repo
        self._interval_s = max(1.0, float(interval_s))
        self._batch_size = max(1, int(batch_size))
        self._image_timeout = timedelta(minutes=max(1, image_timeout_min))
        self._deep_timeout = timedelta(minutes=max(1, deep_research_timeout_min))
        self._running = False

    async def run(self) -> None:
        self._running = True
        logger.info("TriggeredTaskMonitor started interval_s={}", self._interval_s)
        while self._running:
            try:
                await self.check_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("TriggeredTaskMonitor check failed: {}", exc)
            await asyncio.sleep(self._interval_s)

    def stop(self) -> None:
        self._running = False

    async def check_once(self) -> None:
        tasks = await self._runtime_task_repo.list_triggered(
            task_types=[MojingTaskType.IMAGE_ANALYSIS, MojingTaskType.DEEP_RESEARCH],
            limit=self._batch_size,
        )
        for task in tasks:
            await self._check_task(task)

    async def _check_task(self, task: dict[str, Any]) -> None:
        task_type = str(task.get("task_type") or "")
        if task_type == MojingTaskType.DEEP_RESEARCH:
            await self._check_deep_research(task)
        elif task_type == MojingTaskType.IMAGE_ANALYSIS:
            await self._check_image_analysis(task)

    async def _check_deep_research(self, task: dict[str, Any]) -> None:
        payload = task.get("payload") or {}
        report_user_id = str(payload.get("user_id") or task.get("tenant_key") or "")
        if not report_user_id:
            return
        created_at = task.get("created_at") or ""
        trace_id = str(payload.get("trace_id") or task.get("trace_id") or "").strip() or None
        report_id = str(payload.get("report_id") or "").strip() or None

        error_row = await self._deep_report_repo.find_error_since(
            tenant_key=report_user_id,
            since=created_at,
            trace_id=trace_id,
            report_id=report_id,
        )
        if error_row is not None:
            await self._runtime_task_repo.mark_task_failed(
                str(task["task_id"]),
                error="deep research business status=error",
            )
            return

        if await self._deep_report_repo.has_done_since(
            tenant_key=report_user_id,
            since=created_at,
            trace_id=trace_id,
            report_id=report_id,
        ):
            await self._runtime_task_repo.mark_task_succeeded(
                str(task["task_id"]),
                summary="deep research report is available",
            )
            return

        if _is_timeout(created_at, self._deep_timeout):
            await self._runtime_task_repo.mark_task_failed(
                str(task["task_id"]),
                error="deep research completion timeout",
            )

    async def _check_image_analysis(self, task: dict[str, Any]) -> None:
        payload = task.get("payload") or {}
        tenant_key = str(task.get("tenant_key") or payload.get("tenant_key") or "")
        if not tenant_key:
            return
        created_at = task.get("created_at") or ""
        profile = await self._skin_profile_repo.find_profile_since(
            tenant_key=tenant_key,
            since=created_at,
            image_id=str(payload.get("image_id") or "").strip() or None,
            image_ref=str(payload.get("image") or payload.get("image_ref") or "").strip() or None,
            message_id=str(payload.get("message_id") or "").strip() or None,
        )
        if profile is not None:
            if self._image_repo is not None:
                job_id = str(payload.get("job_id") or "").strip()
                try:
                    if job_id:
                        await self._image_repo.mark_profile_available(
                            job_id,
                            profile_id=profile.get("profile_id"),
                        )
                    else:
                        await self._image_repo.mark_profile_available_for_profile(
                            tenant_key,
                            profile,
                        )
                except Exception as exc:
                    logger.warning("TriggeredTaskMonitor image job mark_profile_available failed: {}", exc)
            await self._runtime_task_repo.mark_task_succeeded(
                str(task["task_id"]),
                summary="image analysis profile is available",
            )
            return

        if _is_timeout(created_at, self._image_timeout):
            if self._image_repo is not None:
                job_id = str(payload.get("job_id") or "").strip()
                if job_id:
                    try:
                        await self._image_repo.mark_failed(job_id, error="image analysis completion timeout")
                    except Exception as exc:
                        logger.warning("TriggeredTaskMonitor image job mark_failed failed: {}", exc)
            await self._runtime_task_repo.mark_task_failed(
                str(task["task_id"]),
                error="image analysis completion timeout",
            )


def _is_timeout(created_at: Any, timeout: timedelta) -> bool:
    parsed = _parse_datetime(created_at)
    if parsed is None:
        return False
    return datetime.utcnow() - parsed > timeout


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None
