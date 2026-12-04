from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from Mojing.runtime.snowflake import next_uuidv7_str
from Mojing.storage.postgres_database import PostgresDatabase as Database
from Mojing.utils.cron_time import now_local


class CronRepository:

    def __init__(self, db: Database) -> None:
        self._db = db


    async def add(
        self,
        *,
        tenant_key: str,
        session_key: str,
        cron_type: str,
        task: str,
        run_at: datetime,
        cron_expr: str | None = None,
        interval_s: int | None = None,
    ) -> str:
        job_id = next_uuidv7_str()
        payload = {
            "tenant_key": tenant_key,
            "session_key": session_key,
            "task": task,
            "interval_s": interval_s,
            "cron_expr": cron_expr,
        }
        interval_str = "" if interval_s is None else str(interval_s)
        async with self._db.acquire() as conn:
            if hasattr(conn, "fetchrow"):
                if cron_type == "once":
                    existing = await conn.fetchrow(
                        """
                        SELECT cron_job_id
                        FROM agent.agent_cron_jobs
                        WHERE user_id = $1
                          AND job_type = 'once'
                          AND status = 'active'
                          AND deleted = false
                          AND next_run_at = $2
                          AND coalesce(payload_json->>'task', '') = $3
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        tenant_key,
                        run_at,
                        task,
                    )
                else:
                    existing = await conn.fetchrow(
                        """
                        SELECT cron_job_id
                        FROM agent.agent_cron_jobs
                        WHERE user_id = $1
                          AND job_type = $2
                          AND status = 'active'
                          AND deleted = false
                          AND coalesce(schedule_expr, '') = coalesce($3, '')
                          AND coalesce(payload_json->>'task', '') = $4
                          AND coalesce(payload_json->>'interval_s', '') = $5
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        tenant_key,
                        cron_type,
                        cron_expr,
                        task,
                        interval_str,
                    )
                existing_id = (
                    existing.get("cron_job_id")
                    if existing and hasattr(existing, "get")
                    else None
                )
                if isinstance(existing_id, str) and existing_id.strip():
                    return existing_id.strip()
            try:
                await conn.execute(
                    """
                    INSERT INTO agent.agent_cron_jobs
                        (cron_job_id, user_id, job_type, status, schedule_expr,
                         next_run_at, payload_json, created_at, updated_at, deleted)
                    VALUES
                        ($1, $2, $3, 'active', $4,
                         $5, $6::jsonb, now(), now(), false)
                    """,
                    job_id,
                    tenant_key,
                    cron_type,
                    cron_expr or "",
                    run_at,
                    json.dumps(payload, ensure_ascii=False, default=str),
                )
            except Exception as exc:
                if "uq_agent_cron_jobs" in str(exc) or "unique" in str(exc).lower():
                    if hasattr(conn, "fetchrow"):
                        if cron_type == "once":
                            conflict_row = await conn.fetchrow(
                                """
                                SELECT cron_job_id
                                FROM agent.agent_cron_jobs
                                WHERE user_id = $1
                                  AND job_type = 'once'
                                  AND status = 'active'
                                  AND deleted = false
                                  AND next_run_at = $2
                                  AND coalesce(payload_json->>'task', '') = $3
                                ORDER BY created_at DESC
                                LIMIT 1
                                """,
                                tenant_key,
                                run_at,
                                task,
                            )
                        else:
                            conflict_row = await conn.fetchrow(
                                """
                                SELECT cron_job_id
                                FROM agent.agent_cron_jobs
                                WHERE user_id = $1
                                  AND job_type = $2
                                  AND status = 'active'
                                  AND deleted = false
                                  AND coalesce(schedule_expr, '') = coalesce($3, '')
                                  AND coalesce(payload_json->>'task', '') = $4
                                  AND coalesce(payload_json->>'interval_s', '') = $5
                                ORDER BY created_at DESC
                                LIMIT 1
                                """,
                                tenant_key,
                                cron_type,
                                cron_expr,
                                task,
                                interval_str,
                            )
                        c_id = (
                            conflict_row.get("cron_job_id")
                            if conflict_row and hasattr(conflict_row, "get")
                            else None
                        )
                        if isinstance(c_id, str) and c_id.strip():
                            return c_id.strip()
                raise
        return job_id

    async def get_due_jobs(self) -> list[dict[str, Any]]:
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT cron_job_id, user_id, job_type, schedule_expr,
                       next_run_at, payload_json, last_run_at
                FROM agent.agent_cron_jobs
                WHERE status = 'active'
                  AND next_run_at <= $1
                  AND deleted = false
                ORDER BY next_run_at ASC
                LIMIT 50
                """,
                now_local(),
            )
        return _pg_rows_to_jobs([dict(row) for row in rows])

    async def release_stale_running(self, *, max_age_s: int) -> int:
        cutoff = now_local() - timedelta(seconds=max(max_age_s, 1))
        async with self._db.acquire() as conn:
            status = await conn.execute(
                """
                UPDATE agent.agent_cron_jobs
                SET status = 'active',
                    updated_at = now()
                WHERE status = 'running'
                  AND updated_at <= $1
                  AND deleted = false
                """,
                cutoff,
            )
        return _updated_count(status)

    async def claim_due_jobs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, int(limit or 1))
        async with self._db.acquire() as conn, conn.transaction():
            rows = await conn.fetch(
                """
                    SELECT cron_job_id, user_id, job_type, schedule_expr,
                           next_run_at, payload_json, last_run_at
                    FROM agent.agent_cron_jobs
                    WHERE status = 'active'
                      AND next_run_at <= $1
                      AND deleted = false
                    ORDER BY next_run_at ASC
                    LIMIT $2
                    FOR UPDATE SKIP LOCKED
                    """,
                now_local(),
                limit,
            )
            jobs = _pg_rows_to_jobs([dict(row) for row in rows])
            if jobs:
                await conn.execute(
                    """
                        UPDATE agent.agent_cron_jobs
                        SET status = 'running',
                            updated_at = now()
                        WHERE cron_job_id = ANY($1::text[])
                          AND deleted = false
                        """,
                    [job["id"] for job in jobs],
                )
            return jobs

    async def list_by_tenant(self, tenant_key: str) -> list[dict[str, Any]]:
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT cron_job_id, user_id, job_type, schedule_expr,
                       next_run_at, payload_json, last_run_at
                FROM agent.agent_cron_jobs
                WHERE user_id = $1
                  AND status = 'active'
                  AND deleted = false
                ORDER BY next_run_at ASC
                """,
                tenant_key,
            )
        return [
            {
                "id": job["id"],
                "cron_type": job["cron_type"],
                "cron_expr": job["cron_expr"],
                "interval_s": job["interval_s"],
                "run_at": str(job["run_at"]) if job["run_at"] else None,
                "task": job["task"],
                "last_run_at": str(job.get("last_run_at"))
                if job.get("last_run_at")
                else None,
            }
            for job in _pg_rows_to_jobs([dict(row) for row in rows])
        ]

    async def mark_done(self, job_id: str) -> None:
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                UPDATE agent.agent_cron_jobs
                SET status = 'done',
                    last_run_at = now(),
                    updated_at = now()
                WHERE cron_job_id = $1
                  AND status = 'running'
                  AND deleted = false
                """,
                job_id,
            )

    async def update_next_run(self, job_id: str, next_run_at) -> None:
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                UPDATE agent.agent_cron_jobs
                SET status = 'active',
                    next_run_at = $1,
                    last_run_at = now(),
                    updated_at = now()
                WHERE cron_job_id = $2
                  AND status = 'running'
                  AND deleted = false
                """,
                next_run_at,
                job_id,
            )

    async def release_claim(self, job_id: str) -> None:
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                UPDATE agent.agent_cron_jobs
                SET status = 'active',
                    updated_at = now()
                WHERE cron_job_id = $1
                  AND status = 'running'
                  AND deleted = false
                """,
                job_id,
            )

    async def remove(self, job_id: str, tenant_key: str) -> bool:
        async with self._db.acquire() as conn:
            status = await conn.execute(
                """
                UPDATE agent.agent_cron_jobs
                SET status = 'done',
                    updated_at = now()
                WHERE cron_job_id = $1
                  AND user_id = $2
                  AND status IN ('active', 'running')
                  AND deleted = false
                """,
                job_id,
                tenant_key,
            )
        return _updated_count(status) > 0


def _pg_rows_to_jobs(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for row in rows:
        payload = _decode_json(row.get("payload_json"))
        jobs.append(
            {
                "id": row.get("cron_job_id"),
                "tenant_key": row.get("user_id") or payload.get("tenant_key"),
                "session_key": payload.get("session_key"),
                "cron_type": row.get("job_type"),
                "cron_expr": row.get("schedule_expr") or payload.get("cron_expr"),
                "interval_s": payload.get("interval_s"),
                "run_at": row.get("next_run_at"),
                "task": payload.get("task"),
                "last_run_at": row.get("last_run_at"),
            }
        )
    return jobs


def _decode_json(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _updated_count(status: str) -> int:
    try:
        return int(str(status).split()[-1])
    except (ValueError, IndexError):
        return 0
