"""Mojing 事务发件箱(Transactional Outbox)调度器与后台僵尸任务巡检轮询器。

本模块采用严格的“事务发件箱模式”取代容易产生双写不一致的旧版“双重跳”链路
(Tool -> Postgres -> Redis Stream -> Worker -> Kafka)：
1. 工具将异步任务以 ''status='queued''' 持久化写入 PostgreSQL(''agent.agent_runtime_tasks'')；
2. 任务不再推送进易失的 Redis Stream；
3. 快路径立即尝试通过行级排他锁原子认领(''FOR UPDATE SKIP LOCKED'')，切至 ''sending'' 状态；
4. 抢锁成功的 Pod 携幂等键 ''idempotency_key'' 将 ''*.requested'' 事件发送至 Kafka；
5. 发送成功则原子流转为 ''wait_external'' 等待外部回执；
6. 发送失败则安全回退至 ''queued''(若已耗尽最大重试次数 ''max_attempts'' 则标记 ''failed''、路由至死信队列并触发失败通知唤醒)；
7. 若某 Pod 在发送中途崩溃，任务停留在 ''sending''；60 秒后集群内任意存活 Pod 的 ''OutboxPoller'' 会自动打捞僵尸任务并接续投递。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger

from Mojing.infra.llm_obs import observe_outbox_dlq
from Mojing.runtime.activations.failures import build_runtime_task_failure_activation
from Mojing.runtime.task_protocol import (
    TaskEnvelope,
    TaskExecutionResult,
)
from Mojing.runtime.task_types import MojingTaskType

OUTBOX_TASK_TYPES: tuple[str, ...] = (
    str(MojingTaskType.DEEP_RESEARCH),
    str(MojingTaskType.IMAGE_ANALYSIS),
    str(MojingTaskType.SKIN_DIARY_GENERATION),
    str(MojingTaskType.CABINET_PRODUCT_RESEARCH),
)

OUTBOX_DLQ_TOPICS: dict[str, str] = {
    str(MojingTaskType.SKIN_DIARY_GENERATION): "skin_diary.dlq",
    str(MojingTaskType.DEEP_RESEARCH): "deep_research.dlq",
    str(MojingTaskType.IMAGE_ANALYSIS): "skin_analysis.dlq",
    str(MojingTaskType.CABINET_PRODUCT_RESEARCH): "skincare_cabinet.dlq",
}


def task_envelope_from_outbox_record(record: dict[str, Any]) -> TaskEnvelope:
    """从发件箱数据库行记录重建标准化的 ''TaskEnvelope'' 运行时信封。"""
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
        stream=str(
            record.get("stream_name") or record.get("stream") or record["task_type"]
        ),
        tenant_key=record.get("tenant_key"),
        session_key=record.get("session_key"),
        scope_key=record.get("scope_key"),
        trace_id=record.get("trace_id"),
        service_role=record.get("service_role") or "mojing:agent",
        attempt=int(record.get("attempt") or 1),
        max_attempts=int(record.get("max_attempts") or 3),
    )


class OutboxDispatcher:
    """编排发件箱任务的原子认领、执行器调用与状态机安全流转。"""

    def __init__(
        self,
        *,
        repo: Any,
        executors: dict[str, Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]],
        activation_service: Any | None = None,
        dlq_publisher: Any | None = None,
        pod_name: str | None = None,
        task_types: tuple[str, ...] = OUTBOX_TASK_TYPES,
    ) -> None:
        self.repo = repo
        self._executors = dict(executors)
        self._activation_service = activation_service
        self._dlq_publisher = dlq_publisher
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
        """执行已成功抢占认领的发件箱任务，并推进状态机终态流转。"""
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
                external_job_id = details.get("external_job_id") or details.get(
                    "task_id"
                )
                await self.repo.mark_wait_external(
                    task_id,
                    external_job_id=str(external_job_id) if external_job_id else None,
                    summary=result.summary
                    or f"{envelope.task_type}.requested published",
                )
                logger.info(
                    "outbox.dispatch: succeeded wait_external task_id={} pod={}",
                    task_id,
                    self.pod_name,
                )
                return True
            elif status in {"succeeded", "noop"}:
                details = dict(result.details or {})
                optional_kwargs: dict[str, Any] = {
                    "summary": result.summary,
                    "business_ref_type": details.get("business_ref_type"),
                    "business_ref_id": details.get("business_ref_id"),
                    "output_json": details.get("output_json"),
                }
                await self._call_mark_succeeded(task_id, optional_kwargs)
                logger.info(
                    "outbox.dispatch: succeeded task_id={} pod={}",
                    task_id,
                    self.pod_name,
                )
                return True
            elif status == "failed":
                details = dict(result.details or {})
                error_str = (
                    result.error or result.summary or "outbox executor reported failure"
                )
                if details.get("retryable") is False:
                    await self.repo.mark_failed(
                        task_id,
                        error=error_str,
                        claimed_by=self.pod_name,
                        summary="outbox dispatch not retryable",
                    )
                    await self._publish_dlq(envelope, error_str)
                    await self._trigger_failure_activation(envelope, error_str)
                    return False
                raise RuntimeError(error_str)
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
                await self.repo.mark_failed(
                    task_id,
                    error=error_str,
                    claimed_by=self.pod_name,
                    summary="outbox dispatch exhausted",
                )
                await self._publish_dlq(envelope, error_str)
                await self._trigger_failure_activation(envelope, error_str)
            else:
                await self.repo.revert_to_queued(task_id, error=error_str)
            return False

    async def _call_mark_succeeded(
        self, task_id: str, optional_kwargs: dict[str, Any]
    ) -> None:
        """仅向 ''repo.mark_succeeded'' 透传受支持的非空字段(及摘要文本)，避免旧接口参数冲突。"""
        fn = self.repo.mark_succeeded
        try:
            sig = inspect.signature(fn)
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            accepted = set(sig.parameters.keys())
        except (TypeError, ValueError):
            has_var_kw = False
            accepted = {"summary"}
        kwargs: dict[str, Any] = {"summary": optional_kwargs.get("summary")}
        for k in ("business_ref_type", "business_ref_id", "output_json"):
            val = optional_kwargs.get(k)
            if val is not None and (has_var_kw or k in accepted):
                kwargs[k] = val
        await fn(task_id, **kwargs)

    async def dispatch_fast_path(self, task_id: str) -> bool:
        """快路径尝试：由当前接收请求的 Pod 立即原地认领并派发该发件箱任务。"""
        claimed = await self.repo.claim_outbox_task(
            claimed_by=self.pod_name,
            task_id=task_id,
            task_types=self.task_types,
        )
        if not claimed:
            return False
        return await self.dispatch_record(claimed)

    async def poll_and_dispatch_one(
        self,
        *,
        min_queued_age_s: float = 5.0,
        min_sending_age_s: float = 600.0,
    ) -> bool:
        """基于 ''SKIP LOCKED'' 扫描并原子抢占 1 条可用的待投递或超时僵尸发件箱任务。"""
        claimed = await self.repo.claim_outbox_task(
            claimed_by=self.pod_name,
            min_queued_age_s=min_queued_age_s,
            min_sending_age_s=min_sending_age_s,
            task_types=self.task_types,
        )
        if not claimed:
            return False
        return await self.dispatch_record(claimed)

    async def _publish_dlq(self, envelope: TaskEnvelope, error: str) -> None:
        """将重试耗尽或不可重试的失败发件箱任务路由投递至对应业务死信队列(DLQ)。"""
        if self._dlq_publisher is None:
            return
        dlq_topic = OUTBOX_DLQ_TOPICS.get(
            str(envelope.task_type or ""), f"{envelope.task_type}.dlq"
        )
        observe_outbox_dlq(str(envelope.task_type or "unknown"), dlq_topic)
        dlq_key = str(envelope.tenant_key or envelope.task_id)
        dlq_trace_id = str(envelope.trace_id or "").strip() or f"trace-dlq-{envelope.task_id}"
        dlq_idemp_key = (
            str(getattr(envelope, "dedupe_key", None) or "").strip()
            or f"dlq:{envelope.task_id}"
        )
        dlq_payload = {
            "event_type": f"{envelope.task_type}.dlq",
            "schema_version": "1.0",
            "producer": "mojing-agent-outbox-dlq",
            "idempotency_key": dlq_idemp_key,
            "task_id": envelope.task_id,
            "task_type": str(envelope.task_type),
            "tenant_key": str(envelope.tenant_key or ""),
            "session_key": str(envelope.session_key or ""),
            "trace_id": dlq_trace_id,
            "dlq_reason": str(error or "")[:500],
        }
        try:
            publish_fn = getattr(self._dlq_publisher, "publish", None)
            if not callable(publish_fn):
                return
            res = publish_fn(dlq_payload, topic=dlq_topic, key=dlq_key)
            if inspect.isawaitable(res):
                await res
            logger.info(
                "outbox.dlq published: topic={} task_id={}", dlq_topic, envelope.task_id
            )
        except Exception as exc:
            logger.error(
                "outbox.dlq publish failed: topic={} task_id={} err={}",
                dlq_topic,
                envelope.task_id,
                exc,
            )

    async def _trigger_failure_activation(
        self, envelope: TaskEnvelope, error: str
    ) -> None:
        """复用 Mojing 既有失败提醒构造器，发射异步任务失败系统唤醒通知。"""
        if self._activation_service is None:
            return
        tenant_key = str(
            envelope.tenant_key or envelope.payload.get("tenant_key") or ""
        ).strip()
        source_session_key = str(
            envelope.session_key or envelope.payload.get("session_key") or ""
        )
        business_ref_type = str(envelope.payload.get("business_ref_type") or "") or None
        business_ref_id = (
            str(
                envelope.payload.get("business_ref_id")
                or envelope.payload.get("job_id")
                or ""
            )
            or None
        )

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
            logger.info(
                "outbox.failure_activation enqueued: task_id={}", envelope.task_id
            )
        except Exception as exc:
            logger.warning(
                "outbox.failure_activation failed: task_id={} err={}",
                envelope.task_id,
                exc,
            )


class OutboxPoller:
    """运行在每个存活 Pod 中的后台兜底轮询器，负责打捞遗漏排队的任务与超时僵尸任务。"""

    def __init__(
        self,
        dispatcher: OutboxDispatcher,
        *,
        poll_interval_s: float = 2.0,
        min_queued_age_s: float = 5.0,
        min_sending_age_s: float = 600.0,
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
        self._task = asyncio.create_task(
            self.run(), name=f"outbox-poller-{self.dispatcher.pod_name}"
        )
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
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning("OutboxPoller stop task failed: pod={} err={}", self.dispatcher.pod_name, exc)
            self._task = None
        logger.info("OutboxPoller stopped: pod={}", self.dispatcher.pod_name)
