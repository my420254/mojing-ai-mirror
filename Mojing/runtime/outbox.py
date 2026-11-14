"""Transactional Outbox Dispatcher and Background Poller for Mojing.

This module replaces the "double-hop" (Tool -> Postgres -> Redis Stream -> Worker -> Kafka)
with the Transactional Outbox Pattern:
1. Tool writes task to PostgreSQL (agent.agent_runtime_tasks) with status = 'queued'.
2. The task is NEVER pushed to Redis Stream.
3. Fast-path attempts immediate atomic row claim (FOR UPDATE SKIP LOCKED) -> status = 'sending'.
4. The Pod that successfully locks the row sends the *.requested event to Kafka with idempotency_key.
5. On Kafka success, status is updated to 'wait_external'.
6. On Kafka failure, status reverts to 'queued' (or 'failed' if max_attempts reached, triggering
   failure activation).
7. If a Pod crashes mid-send, the row stays in 'sending'; after 60s, any surviving Pod's OutboxPoller
   reclaims the zombie task and finishes the dispatch.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Awaitable, Callable

from loguru import logger

from simpleclaw.runtime.task_protocol import (
    TaskEnvelope,
    TaskExecutionResult,
)
from Mojing.runtime.activations.failures import build_runtime_task_failure_activation
from Mojing.runtime.task_types import MojingTaskType

OUTBOX_TASK_TYPES: tuple[str, ...] = (
    str(MojingTaskType.DEEP_RESEARCH),
    str(MojingTaskType.IMAGE_ANALYSIS),
    str(MojingTaskType.SKIN_DIARY_GENERATION),
    str(MojingTaskType.CABINET_PRODUCT_RESEARCH),
)


def task_envelope_from_outbox_record(record: dict[str, Any]) -> TaskEnvelope:
    """Reconstruct a clean TaskEnvelope from an outbox database record."""
    payload = record.get("payload_json") or record.get("payload") or {}
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, json.JSONDecodeError):
            payload = {}
    elif not isinstance(payload, dict):
        payload = {}

    return TaskEnvelope(
        task_id=str(record["task_id"]),
        task_type=str(record["task_type"]),
        payload=dict(payload),
        stream=str(record.get("stream_name") or record.get("stream") or record["task_type"]),
        tenant_key=record.get("tenant_key"),
        session_key=record.get("session_key"),
        scope_key=record.get("scope_key"),
        trace_id=record.get("trace_id"),
        service_role=record.get("service_role") or "mojing:agent",
        attempt=int(record.get("attempt") or 1),
        max_attempts=int(record.get("max_attempts") or 3),
    )


class OutboxDispatcher:
    """Orchestrates atomic claim, executor execution, and state transitions for outbox tasks."""

    def __init__(
        self,
        *,
        repo: Any,
        executors: dict[str, Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]],
        activation_service: Any | None = None,
        pod_name: str | None = None,
        task_types: tuple[str, ...] = OUTBOX_TASK_TYPES,
    ) -> None:
        self.repo = repo
        self._executors = dict(executors)
        self._activation_service = activation_service
        self.pod_name = (
            pod_name
            or os.getenv("HOSTNAME", "").strip()
            or os.getenv("POD_NAME", "").strip()
            or f"agent-pod-{os.getpid()}"
        )
        self.task_types = task_types

    def register_executor(
        self,
        task_type: str,
        executor: Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]],
    ) -> None:
        self._executors[task_type] = executor

    async def dispatch_record(self, record: dict[str, Any]) -> bool:
        """Execute a successfully claimed outbox task record and transition states."""
        envelope = task_envelope_from_outbox_record(record)
        executor = self._executors.get(envelope.task_type)
        if not executor:
            err = f"No outbox executor registered for task_type: {envelope.task_type}"
            logger.error("outbox.dispatch: {}", err)
            await self.repo.revert_to_queued(envelope.task_id, error=err)
            return False

        task_id = envelope.task_id
        attempt = envelope.attempt
        max_attempts = envelope.max_attempts

        try:
            result = await executor(envelope)
            status = str(result.status or "").strip().lower()

            if status in {"wait_external", "waiting_external", "triggered", "external"}:
                details = dict(result.details or {})
                external_job_id = details.get("external_job_id") or details.get("task_id")
                await self.repo.mark_wait_external(
                    task_id,
                    external_job_id=str(external_job_id) if external_job_id else None,
                    summary=result.summary or f"{envelope.task_type}.requested published",
                )
                logger.info(
                    "outbox.dispatch: succeeded wait_external task_id={} pod={}",
                    task_id,
                    self.pod_name,
                )
                return True
            elif status in {"succeeded", "noop"}:
                await self.repo.mark_succeeded(task_id, summary=result.summary)
                logger.info("outbox.dispatch: succeeded task_id={} pod={}", task_id, self.pod_name)
                return True
            elif status == "failed":
                raise RuntimeError(result.error or result.summary or "outbox executor reported failure")
            else:
                await self.repo.mark_wait_external(task_id, summary=result.summary)
                return True

        except Exception as exc:
            error_str = str(exc)
            logger.warning(
                "outbox.dispatch failed: task_id={} attempt={}/{} pod={} err={}",
                task_id,
                attempt,
                max_attempts,
                self.pod_name,
                error_str,
            )
            if attempt >= max_attempts:
                # Max retries exhausted: mark failed and trigger notification activation
                await self.repo.mark_failed(
                    task_id,
                    error=error_str,
                    claimed_by=self.pod_name,
                    summary="outbox dispatch exhausted",
                )
                await self._trigger_failure_activation(envelope, error_str)
            else:
                # Under limit: release claim back to queued
                await self.repo.revert_to_queued(task_id, error=error_str)
            return False

    async def dispatch_fast_path(self, task_id: str) -> bool:
        """Fast-path attempt to claim and send immediately from the current pod."""
        claimed = await self.repo.claim_outbox_task(
            claimed_by=self.pod_name,
            task_id=task_id,
            task_types=self.task_types,
        )
        if not claimed:
            # Another worker or scanner already claimed it, or it was cancelled/terminal
            return False
        return await self.dispatch_record(claimed)

    async def poll_and_dispatch_one(
        self,
        *,
        min_queued_age_s: float = 5.0,
        min_sending_age_s: float = 60.0,
    ) -> bool:
        """Scan and atomically claim 1 available outbox task using SKIP LOCKED."""
        claimed = await self.repo.claim_outbox_task(
            claimed_by=self.pod_name,
            min_queued_age_s=min_queued_age_s,
            min_sending_age_s=min_sending_age_s,
            task_types=self.task_types,
        )
        if not claimed:
            return False
        return await self.dispatch_record(claimed)

    async def _trigger_failure_activation(self, envelope: TaskEnvelope, error: str) -> None:
        """Emit failure activation using the existing Mojing failure activation builder."""
        if self._activation_service is None:
            return
        tenant_key = str(envelope.tenant_key or envelope.payload.get("tenant_key") or "").strip()
        source_session_key = str(envelope.session_key or envelope.payload.get("session_key") or "")
        business_ref_type = str(envelope.payload.get("business_ref_type") or "") or None
        business_ref_id = str(envelope.payload.get("business_ref_id") or envelope.payload.get("job_id") or "") or None

        request = build_runtime_task_failure_activation(
            tenant_key=tenant_key,
            source_session_key=source_session_key,
            task_id=envelope.task_id,
            task_type=envelope.task_type,
            error=error,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
        )
        if request is None:
            return
        try:
            await self._activation_service.enqueue(request)
            logger.info("outbox.failure_activation enqueued: task_id={}", envelope.task_id)
        except Exception as exc:
            logger.warning("outbox.failure_activation failed: task_id={} err={}", envelope.task_id, exc)


class OutboxPoller:
    """Background poller running on every Pod to catch pending and zombie outbox tasks."""

    def __init__(
        self,
        dispatcher: OutboxDispatcher,
        *,
        poll_interval_s: float = 2.0,
        min_queued_age_s: float = 5.0,
        min_sending_age_s: float = 60.0,
    ) -> None:
        self.dispatcher = dispatcher
        self._poll_interval_s = max(0.5, float(poll_interval_s))
        self._min_queued_age_s = float(min_queued_age_s)
        self._min_sending_age_s = float(min_sending_age_s)
        self._running = False
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self.run(), name=f"outbox-poller-{self.dispatcher.pod_name}")
        logger.info(
            "OutboxPoller started: pod={} interval={}s queued_age={}s sending_age={}s",
            self.dispatcher.pod_name,
            self._poll_interval_s,
            self._min_queued_age_s,
            self._min_sending_age_s,
        )

    async def run(self) -> None:
        while self._running:
            try:
                # Drain available tasks greedily before sleeping
                while self._running:
                    dispatched = await self.dispatcher.poll_and_dispatch_one(
                        min_queued_age_s=self._min_queued_age_s,
                        min_sending_age_s=self._min_sending_age_s,
                    )
                    if not dispatched:
                        break
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("OutboxPoller error: {}", exc)

            try:
                await asyncio.sleep(self._poll_interval_s)
            except asyncio.CancelledError:
                break

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        logger.info("OutboxPoller stopped: pod={}", self.dispatcher.pod_name)
