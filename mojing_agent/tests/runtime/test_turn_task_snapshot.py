"""Ticket 03 TDD: 热路径单次 SQL 任务快照（TurnTaskSnapshot）真实 PG 集成与轮次缓存测试。"""

from __future__ import annotations

import json
import uuid

import pytest

from Mojing.config import make_agent_postgres_kwargs
from Mojing.infra.uuid_utils import new_uuid7_str
from Mojing.runtime.task_snapshot import (
    TurnTaskSnapshot,
    get_turn_task_snapshot,
    reset_turn_task_snapshot,
    set_turn_task_snapshot,
)
from Mojing.storage.postgres_database import PostgresDatabase


class _CountingDB:
    def __init__(self, real_db: PostgresDatabase) -> None:
        self._real = real_db
        self.acquire_calls = 0

    def acquire_readonly(self, *, tenant_key: str = ""):
        self.acquire_calls += 1
        return self._real.acquire_readonly(tenant_key=tenant_key)

    def acquire(self):
        self.acquire_calls += 1
        return self._real.acquire()


@pytest.mark.asyncio
async def test_turn_task_snapshot_single_sql_roundtrip_and_tenant_isolation() -> None:
    db = PostgresDatabase(**make_agent_postgres_kwargs())
    await db.connect()
    user_a = new_uuid7_str()
    user_b = new_uuid7_str()
    session_a = f"main:snap-{uuid.uuid4().hex[:8]}"
    media_id = f"img_{uuid.uuid4().hex[:12]}"
    task_img = f"task-img-{uuid.uuid4().hex[:8]}"
    task_diary = f"task-diary-{uuid.uuid4().hex[:8]}"
    task_report = f"task-report-{uuid.uuid4().hex[:8]}"
    event_id = f"evt-{uuid.uuid4().hex[:12]}"

    try:
        async with db.acquire() as conn:
            for uid in (user_a, user_b):
                await conn.execute(
                    "INSERT INTO backend.users (id, status) VALUES ($1::uuid, 'active') ON CONFLICT (id) DO NOTHING",
                    uid,
                )
            await conn.execute(
                """
                INSERT INTO backend.media_assets (
                    id, media_id, user_id, tenant_key, session_id, image_id, media_type,
                    source_type, media_url, latest_analysis_status, request_payload_json, deleted
                ) VALUES (
                    $1::uuid, $2, $3::uuid, $3, $4, $2, 'image',
                    'chat_upload', 'https://cdn.example/a.jpg', 'succeeded', '{}'::jsonb, FALSE
                )
                """,
                new_uuid7_str(),
                media_id,
                user_a,
                session_a,
            )
            for tid, ttype, status in (
                (task_img, "image_analysis", "succeeded"),
                (task_diary, "skin_diary_generation", "running"),
                (task_report, "deep_research", "queued"),
            ):
                await conn.execute(
                    """
                    INSERT INTO agent.agent_runtime_tasks (
                        task_id, task_type, stream_name, user_id, tenant_key, session_id,
                        status, input_json, output_json, deleted
                    ) VALUES (
                        $1, $2, 'default', $3, $3, $4,
                        $5, '{}'::jsonb, '{}'::jsonb, FALSE
                    )
                    """,
                    tid,
                    ttype,
                    user_a,
                    session_a,
                    status,
                )
            await conn.execute(
                """
                INSERT INTO agent.agent_completion_events (
                    event_id, user_id, tenant_key, session_id, task_id, task_type,
                    activation_kind, status, dedupe_key, payload_json, deleted
                ) VALUES (
                    $1, $2, $2, $3, $4, 'image_analysis',
                    'image_analysis_completion', 'pending', $5, '{}'::jsonb, FALSE
                )
                """,
                event_id,
                user_a,
                session_a,
                task_img,
                f"dedupe:{event_id}",
            )

        counting_db = _CountingDB(db)
        snap = await TurnTaskSnapshot.fetch(
            counting_db,
            tenant_key=user_a,
            session_key=session_a,
        )
        # Single SQL round-trip fetches media, runtime tasks, and pending completion events!
        assert counting_db.acquire_calls == 1
        assert snap.latest_image_job is not None
        assert snap.latest_image_job["job_id"] == media_id
        assert snap.latest_task("image_analysis")["task_id"] == task_img
        assert snap.latest_task("skin_diary_generation")["status"] == "running"
        assert snap.latest_task("deep_research")["status"] == "queued"
        pending = snap.oldest_pending_event(
            activation_kinds=("image_analysis_completion",),
            session_key=session_a,
        )
        assert pending is not None and pending["event_id"] == event_id

        # ContextVar bind shares the snapshot within the same turn without hitting DB again
        token = set_turn_task_snapshot(snap)
        try:
            cached = await get_turn_task_snapshot(
                counting_db, tenant_key=user_a, session_key=session_a
            )
            assert cached is snap
            assert counting_db.acquire_calls == 1
        finally:
            reset_turn_task_snapshot(token)

        # Tenant isolation: user_b sees none of user_a's media/tasks/events
        snap_b = await TurnTaskSnapshot.fetch(
            counting_db,
            tenant_key=user_b,
            session_key=session_a,
        )
        assert snap_b.latest_image_job is None
        assert snap_b.latest_task("image_analysis") is None
        assert snap_b.pending_events == ()
    finally:
        async with db.acquire() as conn:
            await conn.execute("DELETE FROM agent.agent_completion_events WHERE event_id = $1", event_id)
            await conn.execute("DELETE FROM agent.agent_runtime_tasks WHERE user_id = $1", user_a)
            await conn.execute("DELETE FROM backend.media_assets WHERE media_id = $1", media_id)
            await conn.execute("DELETE FROM backend.users WHERE id = ANY($1::uuid[])", [user_a, user_b])
        await db.close()
