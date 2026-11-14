"""Real PostgreSQL concurrency integration tests for task deduplication and cron deduplication."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import uuid
import pytest

from simpleclaw.runtime.task_protocol import TaskEnvelope
from Mojing.storage.postgres_database import PostgresDatabase
from Mojing.storage.postgres_runtime_task_repo import PostgresRuntimeTaskRepository
from Mojing.storage.cron_repo import CronRepository

REAL_PG_DSN = "postgresql://postgres:123456@127.0.0.1:15432/Mojing"


@pytest.mark.asyncio
async def test_real_pg_concurrent_task_deduplication():
    db = PostgresDatabase(dsn=REAL_PG_DSN)
    await db.connect()
    repo = PostgresRuntimeTaskRepository(db)

    test_user_id = f"user_test_conc_{uuid.uuid4().hex[:8]}"
    dedupe_key = f"scope_dedupe_{uuid.uuid4().hex[:8]}"
    concurrency = 10

    try:
        tasks = [
            TaskEnvelope(
                task_id=f"task_{uuid.uuid4().hex[:12]}",
                task_type="deep_report",
                stream="test_stream",
                tenant_key=test_user_id,
                session_key=f"sess_{test_user_id}",
                scope_key=dedupe_key,
                trace_id=f"trace_{uuid.uuid4().hex[:8]}",
                service_role="agent",
                payload={"query": "test query"},
            )
            for _ in range(concurrency)
        ]

        # Concurrently execute 10 record_queued calls
        results = await asyncio.gather(*(repo.record_queued(t) for t in tasks), return_exceptions=True)

        # Assert no exceptions
        for i, res in enumerate(results):
            assert not isinstance(res, Exception), f"Task {i} failed with exception: {res}"
            assert res is not None, f"Task {i} returned None"

        first_task_id = results[0].task_id
        for i, res in enumerate(results):
            assert res.task_id == first_task_id, f"Task {i} returned {res.task_id}, expected {first_task_id}"

        # Directly verify PostgreSQL table count
        async with db.acquire() as conn:
            row_count = await conn.fetchval(
                """
                SELECT count(*)
                FROM agent.agent_runtime_tasks
                WHERE user_id = $1 AND dedupe_key = $2 AND deleted = false
                """,
                test_user_id,
                dedupe_key,
            )
            assert row_count == 1, f"Expected 1 task row in DB, got {row_count}"
    finally:
        async with db.acquire() as conn:
            await conn.execute("DELETE FROM agent.agent_runtime_tasks WHERE user_id = $1", test_user_id)
        await db.close()


@pytest.mark.asyncio
async def test_real_pg_concurrent_cron_deduplication():
    db = PostgresDatabase(dsn=REAL_PG_DSN)
    await db.connect()
    cron_repo = CronRepository(db)

    test_user_id = f"user_cron_conc_{uuid.uuid4().hex[:8]}"
    test_session_id = f"sess_cron_{test_user_id}"
    task_name = "daily_skincare_routine_check"
    cron_expr = "0 8 * * *"
    concurrency = 10

    try:
        now = datetime.now(timezone.utc)
        results = await asyncio.gather(
            *(
                cron_repo.add(
                    tenant_key=test_user_id,
                    session_key=test_session_id,
                    cron_type="cron",
                    task=task_name,
                    run_at=now,
                    cron_expr=cron_expr,
                    interval_s=None,
                )
                for _ in range(concurrency)
            ),
            return_exceptions=True,
        )

        # Assert no exceptions
        for i, res in enumerate(results):
            assert not isinstance(res, Exception), f"Cron call {i} failed with exception: {res}"
            assert isinstance(res, str) and res.strip(), f"Cron call {i} returned empty id"

        first_job_id = results[0]
        for i, res in enumerate(results):
            assert res == first_job_id, f"Cron call {i} returned {res}, expected {first_job_id}"

        # Directly verify PostgreSQL table count
        async with db.acquire() as conn:
            row_count = await conn.fetchval(
                """
                SELECT count(*)
                FROM agent.agent_cron_jobs
                WHERE user_id = $1 AND (payload_json->>'task') = $2 AND status = 'active' AND deleted = false
                """,
                test_user_id,
                task_name,
            )
            assert row_count == 1, f"Expected 1 active cron job in DB, got {row_count}"
    finally:
        async with db.acquire() as conn:
            await conn.execute("DELETE FROM agent.agent_cron_jobs WHERE user_id = $1", test_user_id)
        await db.close()


@pytest.mark.asyncio
async def test_real_pg_record_queued_does_not_clobber_running_or_succeeded_task():
    db = PostgresDatabase(dsn=REAL_PG_DSN)
    await db.connect()
    repo = PostgresRuntimeTaskRepository(db)

    test_user_id = f"user_task_clobber_{uuid.uuid4().hex[:8]}"
    test_task_id = f"task_clobber_{uuid.uuid4().hex[:12]}"

    try:
        task = TaskEnvelope(
            task_id=test_task_id,
            task_type="skin_analysis",
            stream="test_stream",
            tenant_key=test_user_id,
            session_key=f"sess_{test_user_id}",
            trace_id="trace_test_clobber",
            service_role="agent",
            payload={"skin_type": "oily"},
        )

        # 1. First record_queued
        queued = await repo.record_queued(task)
        assert queued is not None
        assert queued.status == "queued"

        # 2. Simulate task running and completing
        await repo.mark_running(task, summary="analysing")
        await repo.mark_succeeded(task, output_json={"score": 95, "tags": ["clear"]}, summary="completed analysis")

        completed_record = await repo.get(test_task_id)
        assert completed_record is not None
        assert completed_record.status == "succeeded"
        assert completed_record.input_json == {"skin_type": "oily"}
        assert completed_record.output_json == {"score": 95, "tags": ["clear"]}

        # 3. Call record_queued AGAIN with the SAME task_id and attempt=0
        # It must NOT reset status to 'queued' and must NOT wipe output!
        second_call = await repo.record_queued(task)
        assert second_call is not None
        assert second_call.status == "succeeded", f"Expected status 'succeeded', got {second_call.status}"
        assert second_call.output_json == {"score": 95, "tags": ["clear"]}, f"Expected output preserved, got {second_call.output_json}"

        # 4. Call record_queued with HIGHER attempt on already succeeded task
        # It must still NOT reset status to 'queued' or wipe output!
        retry_task = TaskEnvelope(
            task_id=test_task_id,
            task_type="skin_analysis",
            stream="test_stream",
            tenant_key=test_user_id,
            session_key=f"sess_{test_user_id}",
            trace_id="trace_test_clobber_retry",
            service_role="agent",
            attempt=2,
            payload={"skin_type": "oily_updated"},
        )
        third_call = await repo.record_queued(retry_task)
        assert third_call is not None
        assert third_call.status == "succeeded", f"Expected status 'succeeded', got {third_call.status}"
        assert third_call.output_json == {"score": 95, "tags": ["clear"]}, f"Expected output preserved, got {third_call.output_json}"

    finally:
        async with db.acquire() as conn:
            await conn.execute("DELETE FROM agent.agent_runtime_tasks WHERE user_id = $1", test_user_id)
        await db.close()


@pytest.mark.asyncio
async def test_real_pg_once_cron_trigger_time_distinction():
    db = PostgresDatabase(dsn=REAL_PG_DSN)
    await db.connect()
    cron_repo = CronRepository(db)

    test_user_id = f"user_once_{uuid.uuid4().hex[:8]}"
    test_session_id = f"sess_once_{test_user_id}"
    task_name = "提醒我喝水"

    try:
        time_14 = datetime(2026, 11, 8, 14, 0, 0, tzinfo=timezone.utc)
        time_18 = datetime(2026, 11, 8, 18, 0, 0, tzinfo=timezone.utc)

        # 1. Two once reminders at DIFFERENT times must NOT collide!
        job_id_14 = await cron_repo.add(
            tenant_key=test_user_id,
            session_key=test_session_id,
            cron_type="once",
            task=task_name,
            run_at=time_14,
        )
        job_id_18 = await cron_repo.add(
            tenant_key=test_user_id,
            session_key=test_session_id,
            cron_type="once",
            task=task_name,
            run_at=time_18,
        )

        assert job_id_14 != job_id_18, "Once reminders with different run_at must have different job_ids!"

        # 2. Concurrent calls for the SAME once reminder (time_14) MUST deduplicate!
        dup_results = await asyncio.gather(
            *(
                cron_repo.add(
                    tenant_key=test_user_id,
                    session_key=test_session_id,
                    cron_type="once",
                    task=task_name,
                    run_at=time_14,
                )
                for _ in range(5)
            )
        )
        for dup_id in dup_results:
            assert dup_id == job_id_14, f"Expected {job_id_14}, got {dup_id}"

        # 3. Verify exactly 2 active rows in PostgreSQL
        async with db.acquire() as conn:
            row_count = await conn.fetchval(
                """
                SELECT count(*)
                FROM agent.agent_cron_jobs
                WHERE user_id = $1 AND (payload_json->>'task') = $2 AND status = 'active' AND deleted = false
                """,
                test_user_id,
                task_name,
            )
            assert row_count == 2, f"Expected 2 active once jobs in DB, got {row_count}"
    finally:
        async with db.acquire() as conn:
            await conn.execute("DELETE FROM agent.agent_cron_jobs WHERE user_id = $1", test_user_id)
        await db.close()


@pytest.mark.asyncio
async def test_real_pg_record_queued_does_not_clobber_running_or_succeeded_task():
    db = PostgresDatabase(dsn=REAL_PG_DSN)
    await db.connect()
    repo = PostgresRuntimeTaskRepository(db)

    test_user_id = f"user_task_clobber_{uuid.uuid4().hex[:8]}"
    test_task_id = f"task_clobber_{uuid.uuid4().hex[:12]}"

    try:
        task = TaskEnvelope(
            task_id=test_task_id,
            task_type="skin_analysis",
            stream="test_stream",
            tenant_key=test_user_id,
            session_key=f"sess_{test_user_id}",
            trace_id="trace_test_clobber",
            service_role="agent",
            payload={"skin_type": "oily"},
        )

        # 1. First record_queued
        queued = await repo.record_queued(task)
        assert queued is not None
        assert queued.status == "queued"

        # 2. Simulate task running and completing
        await repo.mark_running(task, summary="analysing")
        await repo.mark_succeeded(task, output_json={"score": 95, "tags": ["clear"]}, summary="completed analysis")

        completed_record = await repo.get(test_task_id)
        assert completed_record is not None
        assert completed_record.status == "succeeded"
        assert completed_record.input_json == {"skin_type": "oily"}
        assert completed_record.output_json == {"score": 95, "tags": ["clear"]}

        # 3. Call record_queued AGAIN with the SAME task_id and attempt=0
        # It must NOT reset status to 'queued' and must NOT wipe output!
        second_call = await repo.record_queued(task)
        assert second_call is not None
        assert second_call.status == "succeeded", f"Expected status 'succeeded', got {second_call.status}"
        assert second_call.output_json == {"score": 95, "tags": ["clear"]}, f"Expected output preserved, got {second_call.output_json}"

        # 4. Call record_queued with HIGHER attempt on already succeeded task
        # It must still NOT reset status to 'queued' or wipe output!
        retry_task = TaskEnvelope(
            task_id=test_task_id,
            task_type="skin_analysis",
            stream="test_stream",
            tenant_key=test_user_id,
            session_key=f"sess_{test_user_id}",
            trace_id="trace_test_clobber_retry",
            service_role="agent",
            attempt=2,
            payload={"skin_type": "oily_updated"},
        )
        third_call = await repo.record_queued(retry_task)
        assert third_call is not None
        assert third_call.status == "succeeded", f"Expected status 'succeeded', got {third_call.status}"
        assert third_call.output_json == {"score": 95, "tags": ["clear"]}, f"Expected output preserved, got {third_call.output_json}"

    finally:
        async with db.acquire() as conn:
            await conn.execute("DELETE FROM agent.agent_runtime_tasks WHERE user_id = $1", test_user_id)
        await db.close()
