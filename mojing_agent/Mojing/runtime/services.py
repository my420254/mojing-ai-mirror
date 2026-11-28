from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from loguru import logger

from Mojing.runtime.task_protocol import TaskEnvelope
from Mojing.runtime.task_updater import RuntimeTaskUpdater

if TYPE_CHECKING:
    from Mojing.runtime.task_queue import InMemoryTaskQueue
    from Mojing.runtime.task_state import RuntimeTaskStore


class RuntimeServices:

    def __init__(
        self,
        *,
        task_queue: InMemoryTaskQueue,
        task_state_store: RuntimeTaskStore | None = None,
        action_usage_store: object | None = None,
        outbox_task_types: tuple[str, ...] | set[str] | list[str] | None = None,
        outbox_fast_path: Callable[[str], Awaitable[Any]] | None = None,
        task_card_projector: Callable[[TaskEnvelope], Awaitable[Any]] | None = None,
    ) -> None:
        self._task_queue = task_queue
        self._task_state_store = task_state_store
        self._task_updater = RuntimeTaskUpdater(task_state_store)
        self._action_usage_store = action_usage_store
        self._outbox_task_types: set[str] = set(outbox_task_types or ())
        self._outbox_fast_path = outbox_fast_path
        self._task_card_projector = task_card_projector

    def set_task_card_projector(
        self, projector: Callable[[TaskEnvelope], Awaitable[Any]] | None
    ) -> None:
        self._task_card_projector = projector

    def set_outbox_handler(
        self,
        task_types: tuple[str, ...] | set[str] | list[str],
        fast_path: Callable[[str], Awaitable[Any]] | None = None,
    ) -> None:
        self._outbox_task_types = set(task_types)
        self._outbox_fast_path = fast_path

    @property
    def task_state_store(self) -> RuntimeTaskStore | None:
        return self._task_state_store

    @property
    def task_updater(self) -> RuntimeTaskUpdater:
        return self._task_updater

    async def submit_task(
        self,
        task: TaskEnvelope,
        *,
        tool_name: str | None = None,
        summary: str | None = None,
    ) -> str:
        if self._task_state_store is not None:
            try:
                await self._task_updater.record_queued_required(
                    task,
                    tool_name=tool_name,
                    summary=summary,
                )
            except Exception as exc:
                logger.error(
                    "RuntimeServices.record_queued failed before enqueue: task_id={} error={}",
                    task.task_id,
                    exc,
                )
                raise

        if (
            self._outbox_task_types
            and str(task.task_type or "") in self._outbox_task_types
        ):
            queue_message_id = f"outbox-{task.task_id}"
            if self._task_state_store is not None:
                await self._task_updater.attach_queue_message_id(task, queue_message_id)
            await self._record_action_submitted(task)
            await self._maybe_project_background_task_card(task)

            if self._outbox_fast_path is not None:
                try:
                    asyncio.create_task(self._outbox_fast_path(task.task_id))
                except Exception as exc:
                    logger.warning(
                        "submit_task: outbox fast-path trigger failed: {}", exc
                    )
            return queue_message_id

        try:
            queue_message_id = await self._task_queue.enqueue(task)
        except Exception as exc:
            if self._task_state_store is not None:
                await self._task_updater.mark_failed(
                    task,
                    f"enqueue failed: {exc}",
                    summary="runtime task enqueue failed",
                )
            raise

        if self._task_state_store is not None:
            await self._task_updater.attach_queue_message_id(task, queue_message_id)

        await self._record_action_submitted(task)
        return queue_message_id

    async def _maybe_project_background_task_card(self, task: TaskEnvelope) -> None:
        if self._task_card_projector is None:
            return
        payload = task.payload if isinstance(task.payload, dict) else {}
        source = str(payload.get("source") or "").strip()
        service_role = str(getattr(task, "service_role", "") or "").strip()
        if (
            service_role != "mojing:obligation-dispatch"
            and source not in {"obligation", "skin_profile_sync"}
        ):
            return
        if str(task.task_type or "") not in {"deep_research", "skin_diary_generation"}:
            return
        try:
            await self._task_card_projector(task)
        except Exception as exc:
            logger.warning(
                "submit_task: background task card projection failed task_id={}: {}",
                task.task_id,
                exc,
            )

    async def _record_action_submitted(self, task: TaskEnvelope) -> None:
        store = self._action_usage_store
        if store is None:
            return
        tenant_key = str(
            task.tenant_key or task.payload.get("tenant_key") or ""
        ).strip()
        action_key = str(task.payload.get("action_key") or "").strip()
        if not tenant_key or not action_key:
            return
        try:
            await store.incr_submitted(tenant_key, action_key)
        except Exception as exc:
            logger.warning(
                "RuntimeServices.record_action_submitted failed: task_id={} tenant={} action={} err={}",
                task.task_id,
                tenant_key,
                action_key,
                exc,
            )
