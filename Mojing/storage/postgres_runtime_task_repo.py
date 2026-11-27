"""Agent PostgreSQL 迁移架构下的 ''RuntimeTask'' 持久化仓储。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from loguru import logger

from Mojing.infra.json_utils import parse_json_dict as _parse_json
from Mojing.runtime.task_protocol import (
    RuntimeEvidence,
    RuntimeTaskRecord,
    TaskEnvelope,
    TaskExecutionResult,
)
from Mojing.storage.postgres_database import PostgresDatabase
from Mojing.storage.runtime_task_helpers import (
    claimed_by_host_patterns,
    dict_from_item,
    initial_business_ref,
    json_or_none,
    normalize_status,
    optional_str,
    record_from_item,
)
from Mojing.storage.runtime_task_helpers import (
    task_id as resolve_task_id,
)

_TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")

_PG_SELECT_COLUMNS = """
    task_id,
    task_type,
    stream_name,
    COALESCE(tenant_key, user_id) AS tenant_key,
    session_id AS session_key,
    dedupe_key AS scope_key,
    trace_id,
    service_role,
    tool_name,
    status,
    attempt,
    max_attempts,
    input_json AS payload_json,
    output_json,
    queue_message_id,
    external_task_id AS external_job_id,
    business_ref_type,
    business_ref_id,
    output_summary AS summary,
    claimed_by,
    last_error,
    created_at,
    updated_at,
    completed_at
"""


class PostgresRuntimeTaskRepository:
    """''agent.agent_runtime_tasks'' 运行时异步任务表的读写适配器。"""

    def __init__(self, db: PostgresDatabase) -> None:
        self._db = db

    async def record_queued(
        self,
        task: TaskEnvelope,
        *,
        queue_message_id: str | None = None,
        tool_name: str | None = None,
        summary: str | None = None,
    ) -> RuntimeTaskRecord | None:
        business_ref_type, business_ref_id = initial_business_ref(task)
        try:
            async with self._db.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO agent.agent_runtime_tasks
                        (task_id, task_type, stream_name, user_id, tenant_key, session_id,
                         dedupe_key, trace_id, service_role, tool_name, status, attempt,
                         max_attempts, input_json, output_json, queue_message_id,
                         external_task_id, business_ref_type, business_ref_id,
                         output_summary, last_error, claimed_by, created_at, updated_at,
                         completed_at, deleted)
                    VALUES
                        ($1, $2, $3, $4, $4, $5,
                         $6, $7, $8, $9, 'queued', $10,
                         $11, $12::jsonb, '{}'::jsonb, $13,
                         NULL, $14, $15,
                         $16, NULL, NULL, now(), now(),
                         NULL, false)
                    ON CONFLICT (task_id) DO UPDATE SET
                        status = 'queued',
                        attempt = EXCLUDED.attempt,
                        dedupe_key = EXCLUDED.dedupe_key,
                        trace_id = EXCLUDED.trace_id,
                        service_role = EXCLUDED.service_role,
                        tool_name = EXCLUDED.tool_name,
                        queue_message_id = EXCLUDED.queue_message_id,
                        output_summary = EXCLUDED.output_summary,
                        output_json = '{}'::jsonb,
                        external_task_id = NULL,
                        business_ref_type = EXCLUDED.business_ref_type,
                        business_ref_id = EXCLUDED.business_ref_id,
                        last_error = NULL,
                        claimed_by = NULL,
                        completed_at = NULL,
                        updated_at = now(),
                        deleted = false
                    WHERE agent.agent_runtime_tasks.status IN ('failed', 'cancelled')
                       OR (EXCLUDED.attempt > agent.agent_runtime_tasks.attempt
                           AND agent.agent_runtime_tasks.status NOT IN ('succeeded', 'completed'))
                    """,
                    task.task_id,
                    task.task_type,
                    task.stream,
                    task.tenant_key or "",
                    task.session_key,
                    task.scope_key,
                    task.trace_id,
                    task.service_role,
                    tool_name,
                    int(task.attempt or 0),
                    int(task.max_attempts or 1),
                    json_or_none(dict(task.payload or {})) or "{}",
                    queue_message_id,
                    business_ref_type,
                    business_ref_id,
                    summary,
                )
                await self._record_event(
                    conn,
                    task_id=task.task_id,
                    user_id=task.tenant_key,
                    to_status="queued",
                    trace_id=task.trace_id,
                )
        except Exception as exc:
            if (
                "uq_agent_runtime_tasks_active_dedupe" in str(exc)
                or "unique" in str(exc).lower()
            ) and task.scope_key:
                active = await self.find_active_by_scope_key(
                    tenant_key=task.tenant_key or "",
                    task_type=task.task_type,
                    scope_key=task.scope_key,
                )
                if active and active.get("task_id"):
                    return await self.get(active["task_id"])
            raise
        return await self.get(task.task_id)

    async def attach_queue_message_id(
        self, task: TaskEnvelope | str, queue_message_id: str
    ) -> RuntimeTaskRecord | None:
        task_id = resolve_task_id(task)
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                UPDATE agent.agent_runtime_tasks
                SET queue_message_id = $1,
                    updated_at = now()
                WHERE task_id = $2 AND deleted = false
                """,
                queue_message_id,
                task_id,
            )
        return await self.get(task_id)

    async def mark_running(
        self,
        task: TaskEnvelope | str,
        *,
        claimed_by: str | None = None,
        summary: str | None = None,
    ) -> RuntimeTaskRecord | None:
        return await self._mark_status(
            resolve_task_id(task),
            "running",
            claimed_by=claimed_by,
            summary=summary,
            clear_error=True,
            completed=False,
        )

    async def mark_progress(
        self,
        task: TaskEnvelope | str,
        *,
        stage_code: str,
        progress_percent: int,
        current_title: str,
        summary: str | None = None,
        stage_name: str | None = None,
        output_patch: dict[str, Any] | None = None,
    ) -> RuntimeTaskRecord | None:
        task_id = resolve_task_id(task)
        async with self._db.acquire() as conn:
            output = await self._fetch_output(conn, task_id)
            output.update(
                {
                    "stageCode": str(stage_code or "").strip(),
                    "currentTitle": str(current_title or "").strip(),
                    "progressUpdatedAt": datetime.now(UTC).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                }
            )
            if progress_percent is not None:
                percent = max(0, min(100, int(progress_percent)))
                output["progress"] = percent
                output["progressPercent"] = percent
            if stage_name:
                output["stageName"] = str(stage_name).strip()
            if output_patch:
                output.update(dict(output_patch))
            await conn.execute(
                """
                UPDATE agent.agent_runtime_tasks
                SET external_stage = COALESCE($1, external_stage),
                    output_summary = COALESCE($2, output_summary),
                    output_json = $3::jsonb,
                    updated_at = now()
                WHERE task_id = $4
                  AND status <> ALL($5::text[])
                  AND deleted = false
                """,
                str(stage_code or "").strip() or None,
                summary,
                json_or_none(output) or "{}",
                task_id,
                list(_TERMINAL_STATUSES),
            )
        return await self.get(task_id)

    async def mark_wait_external(
        self,
        task: TaskEnvelope | str,
        *,
        external_job_id: str | None = None,
        summary: str | None = None,
        output_patch: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> RuntimeTaskRecord | None:
        del evidence
        task_id = resolve_task_id(task)
        async with self._db.acquire() as conn:
            output = await self._fetch_output(conn, task_id)
            if output_patch:
                output.update(dict(output_patch))
            update_status = await conn.execute(
                """
                UPDATE agent.agent_runtime_tasks
                SET status = 'wait_external',
                    external_task_id = COALESCE($1, external_task_id),
                    external_status = COALESCE($2, external_status),
                    output_summary = COALESCE($3, output_summary),
                    output_json = $4::jsonb,
                    last_error = NULL,
                    updated_at = now(),
                    completed_at = NULL
                WHERE task_id = $5
                  AND status <> ALL($6::text[])
                  AND deleted = false
                """,
                external_job_id,
                "wait_external",
                summary,
                json_or_none(output) or "{}",
                task_id,
                list(_TERMINAL_STATUSES),
            )
            if _rows_changed(update_status):
                await self._record_event(
                    conn,
                    task_id=task_id,
                    to_status="wait_external",
                    external_task_id=external_job_id,
                )
        return await self.get(task_id)

    async def mark_waiting_external(
        self, task: TaskEnvelope | str, **kwargs: Any
    ) -> RuntimeTaskRecord | None:
        return await self.mark_wait_external(task, **kwargs)

    async def mark_succeeded(
        self,
        task: TaskEnvelope | str,
        *,
        summary: str | None = None,
        business_ref_type: str | None = None,
        business_ref_id: str | None = None,
        output_json: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> RuntimeTaskRecord | None:
        del evidence
        task_id = resolve_task_id(task)
        async with self._db.acquire() as conn:
            update_status = await conn.execute(
                """
                UPDATE agent.agent_runtime_tasks
                SET status = 'succeeded',
                    output_summary = COALESCE($1, output_summary),
                    business_ref_type = COALESCE($2, business_ref_type),
                    business_ref_id = COALESCE($3, business_ref_id),
                    output_json = COALESCE($4::jsonb, output_json),
                    last_error = NULL,
                    updated_at = now(),
                    completed_at = now()
                WHERE task_id = $5
                  AND status <> ALL($6::text[])
                  AND deleted = false
                """,
                summary,
                business_ref_type,
                business_ref_id,
                json_or_none(output_json),
                task_id,
                list(_TERMINAL_STATUSES),
            )
            if _rows_changed(update_status):
                await self._record_event(conn, task_id=task_id, to_status="succeeded")
        return await self.get(task_id)

    async def mark_failed(
        self,
        task: TaskEnvelope | str,
        error: str,
        *,
        claimed_by: str | None = None,
        summary: str | None = None,
        output_patch: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> RuntimeTaskRecord | None:
        del evidence
        task_id = resolve_task_id(task)
        async with self._db.acquire() as conn:
            output = await self._fetch_output(conn, task_id)
            if output_patch:
                output.update(dict(output_patch))
            update_status = await conn.execute(
                """
                UPDATE agent.agent_runtime_tasks
                SET status = 'failed',
                    last_error = $1,
                    claimed_by = COALESCE($2, claimed_by),
                    output_summary = COALESCE($3, output_summary),
                    output_json = $4::jsonb,
                    updated_at = now(),
                    completed_at = now()
                WHERE task_id = $5
                  AND status <> ALL($6::text[])
                  AND deleted = false
                """,
                (error or "")[:2000],
                claimed_by,
                summary,
                json_or_none(output) or "{}",
                task_id,
                list(_TERMINAL_STATUSES),
            )
            if _rows_changed(update_status):
                await self._record_event(
                    conn,
                    task_id=task_id,
                    to_status="failed",
                    error_message=(error or "")[:2000],
                )
        return await self.get(task_id)

    async def claim_outbox_task(
        self,
        *,
        claimed_by: str,
        task_id: str | None = None,
        candidate_task_ids: tuple[str, ...] | list[str] | set[str] | None = None,
        min_queued_age_s: float = 5.0,
        min_sending_age_s: float = 600.0,
        task_types: tuple[str, ...] | list[str] | set[str] = (
            "deep_research",
            "image_analysis",
            "skin_diary_generation",
            "cabinet_product_research",
        ),
    ) -> dict[str, Any] | None:
        """借助条件行级锁原子认领一条事务发件箱(Outbox)任务。

        基于 PostgreSQL ''FOR UPDATE SKIP LOCKED'' 彻底消除多 Pod Worker 间的并发争抢竞态，
        确保同一任务在任意时刻有且仅有 1 个实例认领并原子切换至 ''sending'' 状态。
        """
        target_types = list(task_types)
        candidate_ids = (
            list(candidate_task_ids) if candidate_task_ids is not None else None
        )
        async with self._db.acquire() as conn:
            if task_id:
                sql = f"""
                UPDATE agent.agent_runtime_tasks
                SET status = 'sending',
                    claimed_by = $1,
                    attempt = attempt + 1,
                    updated_at = now()
                WHERE task_id = (
                    SELECT task_id
                    FROM agent.agent_runtime_tasks
                    WHERE task_id = $2
                      AND status = 'queued'
                      AND task_type = ANY($3::text[])
                      AND attempt < max_attempts
                      AND deleted = false
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING {_PG_SELECT_COLUMNS};
                """
                row = await conn.fetchrow(sql, claimed_by, task_id, target_types)
            else:
                sql = f"""
                UPDATE agent.agent_runtime_tasks
                SET status = 'sending',
                    claimed_by = $1,
                    attempt = attempt + 1,
                    updated_at = now()
                WHERE task_id = (
                    SELECT task_id
                    FROM agent.agent_runtime_tasks
                    WHERE (
                        (status = 'queued' AND updated_at < now() - ($2 || ' seconds')::interval)
                        OR
                        (status = 'sending' AND updated_at < now() - ($3 || ' seconds')::interval)
                    )
                      AND task_type = ANY($4::text[])
                      AND ($5::text[] IS NULL OR task_id = ANY($5::text[]))
                      AND attempt < max_attempts
                      AND deleted = false
                    ORDER BY created_at ASC
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1
                )
                RETURNING {_PG_SELECT_COLUMNS};
                """
                row = await conn.fetchrow(
                    sql,
                    claimed_by,
                    str(float(min_queued_age_s)),
                    str(float(min_sending_age_s)),
                    target_types,
                    candidate_ids,
                )
            if row:
                task_dict = dict_from_item(dict(row))
                await self._record_event(
                    conn,
                    task_id=task_dict["task_id"],
                    user_id=task_dict.get("tenant_key") or "",
                    to_status="sending",
                    trace_id=task_dict.get("trace_id"),
                )
                return task_dict
            return None

    async def revert_to_queued(
        self,
        task: TaskEnvelope | str,
        *,
        error: str = "",
    ) -> RuntimeTaskRecord | None:
        """将发送/派发失败的任务安全回退至 ''queued'' 状态以便退避重试。"""
        task_id = resolve_task_id(task)
        async with self._db.acquire() as conn:
            update_status = await conn.execute(
                """
                UPDATE agent.agent_runtime_tasks
                SET status = 'queued',
                    last_error = $1,
                    claimed_by = NULL,
                    updated_at = now()
                WHERE task_id = $2
                  AND status = 'sending'
                  AND deleted = false
                """,
                (error or "")[:2000],
                task_id,
            )
            if _rows_changed(update_status):
                await self._record_event(
                    conn,
                    task_id=task_id,
                    to_status="queued",
                    error_message=(error or "")[:2000],
                )
        return await self.get(task_id)

    async def mark_cancelled(
        self,
        task: TaskEnvelope | str,
        *,
        summary: str | None = None,
        output_patch: dict[str, Any] | None = None,
    ) -> RuntimeTaskRecord | None:
        task_id = resolve_task_id(task)
        async with self._db.acquire() as conn:
            output = await self._fetch_output(conn, task_id)
            if output_patch:
                output.update(dict(output_patch))
            update_status = await conn.execute(
                """
                UPDATE agent.agent_runtime_tasks
                SET status = 'cancelled',
                    output_summary = COALESCE($1, output_summary),
                    output_json = $2::jsonb,
                    updated_at = now(),
                    completed_at = now()
                WHERE task_id = $3
                  AND status <> ALL($4::text[])
                  AND deleted = false
                """,
                summary,
                json_or_none(output) or "{}",
                task_id,
                list(_TERMINAL_STATUSES),
            )
            if _rows_changed(update_status):
                await self._record_event(conn, task_id=task_id, to_status="cancelled")
        return await self.get(task_id)

    async def mark_finished(
        self, task: TaskEnvelope, result: TaskExecutionResult
    ) -> RuntimeTaskRecord | None:
        status = normalize_status(result.status)
        details = dict(result.details or {})
        if status == "failed":
            return await self.mark_failed(
                task,
                result.error or "runtime task failed",
                summary=result.summary,
                evidence=result.evidence,
            )
        if status == "wait_external":
            return await self.mark_wait_external(
                task,
                external_job_id=optional_str(details.get("external_job_id")),
                summary=result.summary,
                evidence=result.evidence,
            )
        output_json = dict(details)
        if str(result.status or "").strip().lower() == "noop":
            output_json["outcome"] = "noop"
        return await self.mark_succeeded(
            task,
            summary=result.summary,
            business_ref_type=optional_str(details.get("business_ref_type")),
            business_ref_id=optional_str(details.get("business_ref_id")),
            output_json=output_json or None,
            evidence=result.evidence,
        )

    async def mark_task_failed(self, task_id: str, *, error: str) -> None:
        await self.mark_failed(str(task_id), error)

    async def list_wait_external(
        self,
        *,
        task_types: list[str] | tuple[str, ...],
        limit: int = 100,
        claimed_by_values: list[str] | tuple[str, ...] | None = None,
        claimed_by_hosts: list[str] | tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        return await self._list_by_statuses(
            statuses=("wait_external",),
            task_types=task_types,
            limit=limit,
            claimed_by_values=claimed_by_values,
            claimed_by_hosts=claimed_by_hosts,
        )

    async def fail_stale_tasks(
        self,
        *,
        max_age_s: int = 600,
        statuses: tuple[str, ...] = ("wait_external", "running"),
        task_types: list[str] | tuple[str, ...] | None = None,
        tenant_key: str | None = None,
        error_message: str = "EXTERNAL_TIMEOUT: 任务执行超时或外部服务无响应",
    ) -> int:
        """扫描并收割长时间未更新的僵尸任务(默认 wait_external / running)，置为 failed 并记录审计流水。"""
        if max_age_s <= 0:
            return 0
        cutoff = datetime.now(UTC) - timedelta(seconds=max(max_age_s, 1))
        async with self._db.acquire() as conn:
            query = """
                SELECT task_id, status, user_id, trace_id, external_task_id, external_service
                FROM agent.agent_runtime_tasks
                WHERE status = ANY($1::text[])
                  AND updated_at <= $2
                  AND deleted = false
            """
            params: list[Any] = [list(statuses), cutoff]
            if tenant_key:
                params.append(tenant_key)
                query += f" AND user_id = ${len(params)}"
            if task_types:
                params.append(list(task_types))
                query += f" AND task_type = ANY(${len(params)}::text[])"

            rows = await conn.fetch(query, *params)
            if not rows:
                return 0

            task_ids = [r["task_id"] for r in rows]
            await conn.execute(
                """
                UPDATE agent.agent_runtime_tasks
                SET status = 'failed',
                    last_error = $1,
                    output_summary = COALESCE(output_summary, $1),
                    updated_at = now(),
                    completed_at = now()
                WHERE task_id = ANY($2::text[])
                  AND status = ANY($3::text[])
                  AND deleted = false
                """,
                error_message[:2000],
                task_ids,
                list(statuses),
            )

            return len(task_ids)

    async def get(self, task_id: str) -> RuntimeTaskRecord | None:
        row = await self._fetch_task(str(task_id))
        return record_from_item(row) if row else None

    async def get_retry_envelope(self, task_id: str) -> TaskEnvelope | None:
        """用户重试触发时保留原任务的路由键与串行化互斥作用域。"""
        row = await self._fetch_task(str(task_id))
        if not row:
            return None
        data = dict_from_item(row)
        return TaskEnvelope(
            task_type=data["task_type"],
            stream=data["stream_name"],
            payload=data["payload"],
            tenant_key=data.get("tenant_key"),
            session_key=data.get("session_key"),
            scope_key=data.get("scope_key"),
            service_role=data.get("service_role"),
            max_attempts=int(data.get("max_attempts") or 3),
        )

    async def claim_recoverable_internal_tasks(
        self,
        *,
        excluded_task_types: list[str] | tuple[str, ...],
        queued_min_age_s: float = 0.0,
        running_stale_s: float = 300.0,
        limit: int = 200,
    ) -> list[TaskEnvelope]:
        """扫描并认领挂起或因进程中断卡住的 Agent 内部轻量任务，实现零 Redis Streams 下的 PG 崩溃自愈。"""
        excluded = [str(t) for t in excluded_task_types if str(t)]
        q_age = max(0.0, float(queued_min_age_s or 0.0))
        r_age = max(5.0, float(running_stale_s or 300.0))
        eff_limit = max(1, min(int(limit or 200), 500))
        envelopes: list[TaskEnvelope] = []
        async with self._db.acquire() as conn:
            async with conn.transaction():
                rows = await conn.fetch(
                    f"""
                    SELECT {_PG_SELECT_COLUMNS}
                    FROM agent.agent_runtime_tasks
                    WHERE deleted = false
                      AND task_type <> ALL($1::text[])
                      AND (
                          (status = 'queued' AND updated_at <= now() - ($2 * interval '1 second'))
                          OR (status = 'running' AND updated_at <= now() - ($3 * interval '1 second'))
                      )
                    ORDER BY created_at ASC
                    LIMIT $4
                    FOR UPDATE SKIP LOCKED
                    """,
                    excluded,
                    q_age,
                    r_age,
                    eff_limit,
                )
                for raw in rows:
                    data = dict_from_item(dict(raw))
                    tid = str(data["task_id"])
                    status = str(data.get("status") or "").strip().lower()
                    attempt = int(data.get("attempt") or 0)
                    max_attempts = max(1, int(data.get("max_attempts") or 3))
                    if status == "running":
                        if attempt + 1 >= max_attempts:
                            await conn.execute(
                                """
                                UPDATE agent.agent_runtime_tasks
                                SET status = 'failed',
                                    last_error = COALESCE(last_error, 'internal task crashed before completion'),
                                    output_summary = 'final_failure',
                                    completed_at = now(),
                                    updated_at = now()
                                WHERE task_id = $1 AND deleted = false
                                """,
                                tid,
                            )
                            continue
                        attempt += 1
                    await conn.execute(
                        """
                        UPDATE agent.agent_runtime_tasks
                        SET status = 'queued',
                            attempt = $2,
                            updated_at = now()
                        WHERE task_id = $1 AND deleted = false
                        """,
                        tid,
                        attempt,
                    )
                    envelopes.append(
                        TaskEnvelope(
                            task_id=tid,
                            task_type=str(data["task_type"]),
                            stream=str(data.get("stream_name") or data["task_type"]),
                            payload=dict(data.get("payload") or {}),
                            tenant_key=data.get("tenant_key"),
                            session_key=data.get("session_key"),
                            scope_key=data.get("scope_key"),
                            trace_id=data.get("trace_id"),
                            service_role=data.get("service_role") or "mojing:agent",
                            attempt=attempt,
                            max_attempts=max_attempts,
                        )
                    )
        return envelopes

    async def find_latest_task_for(
        self, *, tenant_key: str, task_type: str
    ) -> dict[str, Any] | None:
        row = await self._fetch_one(
            """
            SELECT {cols}
            FROM agent.agent_runtime_tasks
            WHERE user_id = $1 AND task_type = $2 AND deleted = false
            ORDER BY created_at DESC, updated_at DESC
            LIMIT 1
            """,
            tenant_key,
            task_type,
        )
        return dict_from_item(row) if row else None

    async def has_succeeded_task_for(self, *, tenant_key: str, task_type: str) -> bool:
        async with self._db.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT 1
                FROM agent.agent_runtime_tasks
                WHERE user_id = $1 AND task_type = $2 AND status = 'succeeded' AND deleted = false
                LIMIT 1
                """,
                tenant_key,
                task_type,
            )
        return row is not None

    async def find_latest_succeeded_task_for(
        self, *, tenant_key: str, task_type: str
    ) -> dict[str, Any] | None:
        row = await self._fetch_one(
            """
            SELECT {cols}
            FROM agent.agent_runtime_tasks
            WHERE user_id = $1 AND task_type = $2 AND status = 'succeeded' AND deleted = false
            ORDER BY completed_at DESC, updated_at DESC, created_at DESC
            LIMIT 1
            """,
            tenant_key,
            task_type,
        )
        return dict_from_item(row) if row else None

    async def find_latest_active_task_for(
        self,
        *,
        tenant_key: str,
        task_type: str,
        session_key: str | None = None,
    ) -> dict[str, Any] | None:
        statuses = ("queued", "running", "wait_external")
        params: list[Any] = [tenant_key, task_type, statuses]
        session_clause = ""
        if session_key:
            session_clause = " AND session_id = $4"
            params.append(session_key)
        row = await self._fetch_one(
            f"""
            SELECT {{cols}}
            FROM agent.agent_runtime_tasks
            WHERE user_id = $1
              AND task_type = $2
              AND status = ANY($3::text[])
              {session_clause}
              AND deleted = false
            ORDER BY created_at DESC, updated_at DESC
            LIMIT 1
            """,
            *params,
        )
        return dict_from_item(row) if row else None

    async def list_active_obligation_tasks(
        self,
        *,
        tenant_key: str,
        action_keys: list[str] | tuple[str, ...] = (),
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 20), 100))
        keys = [str(key).strip() for key in action_keys if str(key).strip()]
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT {cols}
                FROM agent.agent_runtime_tasks
                WHERE user_id = $1
                  AND status = ANY($2::text[])
                  AND service_role = 'mojing:obligation-dispatch'
                  AND input_json->>'source' = 'obligation'
                  AND ($3::text[] = '{{}}'::text[] OR input_json->>'action_key' = ANY($3::text[]))
                  AND deleted = false
                ORDER BY created_at DESC, updated_at DESC
                LIMIT $4
                """.format(cols=_PG_SELECT_COLUMNS),
                tenant_key,
                ["queued", "running", "wait_external"],
                keys,
                limit,
            )
        return [dict_from_item(dict(row)) for row in rows]

    async def find_active_by_scope_key(
        self, *, tenant_key: str, task_type: str, scope_key: str
    ) -> dict[str, Any] | None:
        row = await self._fetch_one(
            """
            SELECT {cols}
            FROM agent.agent_runtime_tasks
            WHERE user_id = $1 AND task_type = $2 AND dedupe_key = $3
              AND status IN ('queued', 'sending', 'running', 'wait_external')
              AND deleted = false
            ORDER BY created_at DESC, updated_at DESC
            LIMIT 1
            """,
            tenant_key,
            task_type,
            scope_key,
        )
        return dict_from_item(row) if row else None

    async def find_latest_by_scope_key(
        self, *, tenant_key: str, task_type: str, scope_key: str
    ) -> dict[str, Any] | None:
        row = await self._fetch_one(
            """
            SELECT {cols}
            FROM agent.agent_runtime_tasks
            WHERE user_id = $1 AND task_type = $2 AND dedupe_key = $3 AND deleted = false
            ORDER BY created_at DESC, updated_at DESC
            LIMIT 1
            """,
            tenant_key,
            task_type,
            scope_key,
        )
        return dict_from_item(row) if row else None

    async def find_latest_by_source_task_id(
        self, *, tenant_key: str, task_type: str, source_task_id: str
    ) -> dict[str, Any] | None:
        source_task_id = str(source_task_id or "").strip()
        if not source_task_id:
            return None
        row = await self._fetch_one(
            """
            SELECT {cols}
            FROM agent.agent_runtime_tasks
            WHERE user_id = $1
              AND task_type = $2
              AND input_json->>'source_task_id' = $3
              AND deleted = false
            ORDER BY created_at DESC, updated_at DESC
            LIMIT 1
            """,
            tenant_key,
            task_type,
            source_task_id,
        )
        return dict_from_item(row) if row else None

    async def find_latest_handoff_dispatch(
        self, *, tenant_key: str, session_key: str, action_key: str
    ) -> dict[str, Any] | None:
        row = await self._fetch_one(
            """
            SELECT {cols}
            FROM agent.agent_runtime_tasks
            WHERE user_id = $1
              AND session_id = $2
              AND task_type = 'subagent_dispatch'
              AND input_json->>'action_key' = $3
              AND input_json #>> '{handoff_contract,intent}' = 'handoff'
              AND deleted = false
            ORDER BY created_at DESC, updated_at DESC
            LIMIT 1
            """,
            tenant_key,
            session_key,
            action_key,
        )
        return dict_from_item(row) if row else None

    async def find_latest_by_parent_handoff_task_id(
        self, *, tenant_key: str, task_type: str, parent_handoff_task_id: str
    ) -> dict[str, Any] | None:
        parent_handoff_task_id = str(parent_handoff_task_id or "").strip()
        if not tenant_key or not task_type or not parent_handoff_task_id:
            return None
        row = await self._fetch_one(
            """
            SELECT {cols}
            FROM agent.agent_runtime_tasks
            WHERE user_id = $1
              AND task_type = $2
              AND input_json->>'parent_handoff_task_id' = $3
              AND deleted = false
            ORDER BY created_at DESC, updated_at DESC
            LIMIT 1
            """,
            tenant_key,
            task_type,
            parent_handoff_task_id,
        )
        return dict_from_item(row) if row else None

    async def list_recent(
        self, *, tenant_key: str = "", limit: int = 20
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 20), 200))
        if tenant_key:
            rows = await self._fetch_many(
                """
                SELECT {cols}
                FROM agent.agent_runtime_tasks
                WHERE user_id = $1 AND deleted = false
                ORDER BY created_at DESC
                LIMIT $2
                """,
                tenant_key,
                limit,
            )
        else:
            rows = await self._fetch_many(
                """
                SELECT {cols}
                FROM agent.agent_runtime_tasks
                WHERE deleted = false
                ORDER BY created_at DESC
                LIMIT $1
                """,
                limit,
            )
        return [dict_from_item(row) for row in rows]

    async def list_recent_updates(
        self,
        *,
        tenant_key: str | None = None,
        session_key: str | None = None,
        since_ms: int | None = None,
        limit: int = 20,
    ) -> list[RuntimeTaskRecord]:
        limit = max(1, min(int(limit or 20), 200))
        where = ["deleted = false"]
        params: list[Any] = []
        if tenant_key:
            params.append(tenant_key)
            where.append(f"user_id = ${len(params)}")
        if session_key:
            params.append(session_key)
            where.append(f"session_id = ${len(params)}")
        if since_ms is not None:
            params.append(datetime.utcfromtimestamp(int(since_ms) / 1000))
            where.append(f"updated_at >= ${len(params)}")
        params.append(limit)
        rows = await self._fetch_many(
            f"""
            SELECT {{cols}}
            FROM agent.agent_runtime_tasks
            WHERE {" AND ".join(where)}
            ORDER BY updated_at DESC
            LIMIT ${len(params)}
            """,
            *params,
        )
        return [record_from_item(row) for row in rows]

    async def record_evidence(
        self, task_id: str, evidence: RuntimeEvidence | list[RuntimeEvidence]
    ) -> list[RuntimeEvidence]:
        del task_id
        return evidence if isinstance(evidence, list) else [evidence]

    async def list_evidence(self, task_id: str) -> list[RuntimeEvidence]:
        del task_id
        return []

    async def _list_by_statuses(
        self,
        *,
        statuses: tuple[str, ...],
        task_types: list[str] | tuple[str, ...],
        limit: int,
        claimed_by_values: list[str] | tuple[str, ...] | None = None,
        claimed_by_hosts: list[str] | tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        types = [str(t) for t in task_types if str(t)]
        if not types:
            return []
        limit = max(1, min(int(limit or 100), 500))
        claimed_by_clause = ""
        claimed_by_args: list[str] = []
        exact_claimed_by = tuple(
            str(v or "").strip()
            for v in claimed_by_values or ()
            if str(v or "").strip()
        )
        if exact_claimed_by:
            claimed_by_clause = " AND claimed_by = ANY($3::text[])"
            claimed_by_args = list(exact_claimed_by)
        else:
            patterns = claimed_by_host_patterns(claimed_by_hosts)
            if patterns:
                claimed_by_clause = " AND claimed_by LIKE ANY($3::text[])"
                claimed_by_args = patterns
        if claimed_by_clause:
            rows = await self._fetch_many(
                f"""
                SELECT {{cols}}
                FROM agent.agent_runtime_tasks
                WHERE status = ANY($1::text[])
                  AND task_type = ANY($2::text[])
                  AND deleted = false
                  {claimed_by_clause}
                ORDER BY created_at ASC
                LIMIT $4
                """,
                list(statuses),
                types,
                claimed_by_args,
                limit,
            )
        else:
            rows = await self._fetch_many(
                """
                SELECT {cols}
                FROM agent.agent_runtime_tasks
                WHERE status = ANY($1::text[])
                  AND task_type = ANY($2::text[])
                  AND deleted = false
                ORDER BY created_at ASC
                LIMIT $3
                """,
                list(statuses),
                types,
                limit,
            )
        return [dict_from_item(row) for row in rows]

    async def _mark_status(
        self,
        task_id: str,
        status: str,
        *,
        claimed_by: str | None = None,
        summary: str | None = None,
        clear_error: bool = False,
        completed: bool = False,
    ) -> RuntimeTaskRecord | None:
        async with self._db.acquire() as conn:
            update_status = await conn.execute(
                """
                UPDATE agent.agent_runtime_tasks
                SET status = $1,
                    claimed_by = COALESCE($2, claimed_by),
                    output_summary = COALESCE($3, output_summary),
                    last_error = CASE WHEN $4 THEN NULL ELSE last_error END,
                    updated_at = now(),
                    completed_at = CASE WHEN $5 THEN now() ELSE NULL END
                WHERE task_id = $6
                  AND status <> ALL($7::text[])
                  AND deleted = false
                """,
                status,
                claimed_by,
                summary,
                clear_error,
                completed,
                task_id,
                list(_TERMINAL_STATUSES),
            )
            if _rows_changed(update_status):
                await self._record_event(conn, task_id=task_id, to_status=status)
        return await self.get(task_id)

    async def _fetch_task(self, task_id: str) -> dict[str, Any] | None:
        return await self._fetch_one(
            """
            SELECT {cols}
            FROM agent.agent_runtime_tasks
            WHERE task_id = $1 AND deleted = false
            LIMIT 1
            """,
            task_id,
        )

    async def _fetch_one(self, sql_template: str, *args: Any) -> dict[str, Any] | None:
        sql = sql_template.format(cols=_PG_SELECT_COLUMNS)
        async with self._db.acquire() as conn:
            row = await conn.fetchrow(sql, *args)
        return dict(row) if row else None

    async def _fetch_many(self, sql_template: str, *args: Any) -> list[dict[str, Any]]:
        sql = sql_template.format(cols=_PG_SELECT_COLUMNS)
        async with self._db.acquire() as conn:
            rows = await conn.fetch(sql, *args)
        return [dict(row) for row in rows]

    async def _fetch_output(self, conn: Any, task_id: str) -> dict[str, Any]:
        row = await conn.fetchrow(
            "SELECT output_json FROM agent.agent_runtime_tasks WHERE task_id = $1 AND deleted = false",
            task_id,
        )
        if not row:
            return {}
        return _parse_json(row["output_json"])

    async def _record_event(
        self,
        conn: Any,
        *,
        task_id: str,
        user_id: str | None = None,
        to_status: str,
        external_task_id: str | None = None,
        trace_id: str | None = None,
        error_message: str | None = None,
    ) -> None:
        del conn, task_id, to_status, user_id, external_task_id, trace_id, error_message
        return None


def _rows_changed(status: Any) -> bool:
    try:
        return int(str(status).rsplit(" ", 1)[-1]) > 0
    except (TypeError, ValueError):
        return True
