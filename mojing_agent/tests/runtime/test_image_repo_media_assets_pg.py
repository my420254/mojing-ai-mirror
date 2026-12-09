"""Ticket 06 TDD: Real PostgreSQL contract tests for backend.media_assets convergence & UUIDv7 PKs."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
import uuid

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from Mojing.api.routes.task_actions import router as task_actions_router
from Mojing.infra.uuid_utils import new_uuid7_str
from Mojing.storage.image_repo import ImageRepository
from Mojing.storage.postgres_database import PostgresDatabase, ensure_agent_schema


def _load_pg_kwargs() -> dict[str, object]:
    dsn = os.getenv("AGENT_POSTGRES_DSN", "").strip()
    if not dsn:
        env_path = Path(__file__).resolve().parents[2] / ".env"
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("AGENT_POSTGRES_DSN="):
                    dsn = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
    if not dsn:
        dsn = "postgresql://mojing:mojing_dev_pw_change_me@127.0.0.1:5432/mojing"
    return {"dsn": dsn, "min_size": 2, "max_size": 6}


def _migration_000006_sql() -> str:
    mig = (
        Path(__file__).resolve().parents[3]
        / "mojing-backend"
        / "migrations"
        / "000006_converge_agent_media_assets.up.sql"
    )
    return mig.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_migration_000006_idempotent_backfill_and_image_repo_uuidv7_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = PostgresDatabase(**_load_pg_kwargs())
    await db.connect()
    await ensure_agent_schema(db)

    uuid_tenant = new_uuid7_str()
    non_uuid_tenant = f"device_tenant_{uuid.uuid4().hex[:10]}"
    legacy_media_id = f"legacy_media_{uuid.uuid4().hex[:12]}"
    sql_000006 = _migration_000006_sql()

    try:
        async with db.acquire() as conn:
            # Ensure backend.users parent exists if user_id FK is enforced in backend.media_assets
            users_reg = await conn.fetchval("SELECT to_regclass('backend.users')")
            if users_reg is not None:
                await conn.execute(
                    """
                    INSERT INTO backend.users (id, nickname)
                    VALUES ($1::uuid, 'media_pg_test_user')
                    ON CONFLICT (id) DO NOTHING
                    """,
                    uuid_tenant,
                )

            # 1. Seed a legacy row in agent.agent_media_assets and execute 000006 twice (idempotency + backfill)
            await conn.execute(sql_000006)
            legacy_reg = await conn.fetchval("SELECT to_regclass('agent.agent_media_assets')")
            if legacy_reg is not None:
                await conn.execute(
                    """
                    INSERT INTO agent.agent_media_assets
                        (media_id, user_id, tenant_key, session_id, message_id,
                         media_type, media_kind, image_id, media_url, focus,
                         latest_analysis_status, owner_user_id, created_at, updated_at, deleted)
                    VALUES
                        ($1, $2, $2, 'main:legacy_s1', 'msg_legacy_1',
                         'image', 'selfie', 'img_legacy_sha', 'https://cdn.example.com/legacy_face.jpg', 'image_full',
                         'succeeded', $3::uuid, now(), now(), false)
                    """,
                    legacy_media_id,
                    uuid_tenant,
                    uuid_tenant,
                )
                await conn.execute(sql_000006)
                await conn.execute(sql_000006)
                backfilled_count = await conn.fetchval(
                    "SELECT count(*) FROM backend.media_assets WHERE media_id = $1 AND deleted = false",
                    legacy_media_id,
                )
                assert backfilled_count == 1, "000006 must backfill legacy row exactly once idempotently"

        repo = ImageRepository(db)

        # 2. UUID tenant_key create_job -> UUIDv7 PK & UUIDv7 hex job_id
        job_uuid = await repo.create_job(
            tenant_key=uuid_tenant,
            session_key="app:sess_uuid",
            image_ref="https://tos.volces.com/photos/selfie_uuid.jpg?X-Tos-Signature=temp123",
            message_id="msg_uuid_01",
            owner_user_id=uuid_tenant,
        )
        assert uuid.UUID(hex=job_uuid["job_id"]).version == 7
        assert job_uuid["image_ref"] == "https://tos.volces.com/photos/selfie_uuid.jpg"

        # 3. Non-UUID tenant_key create_job (user_id NULL, tenant_key populated, no ::uuid cast crash)
        job_non_uuid = await repo.create_job(
            tenant_key=non_uuid_tenant,
            session_key="main:dev_001",
            image_ref="https://cdn.example.com/mirror_capture.jpg",
            message_id="msg_dev_01",
        )
        assert uuid.UUID(hex=job_non_uuid["job_id"]).version == 7

        async with db.acquire() as conn:
            pk_uuid_row = await conn.fetchrow(
                "SELECT id, user_id, tenant_key FROM backend.media_assets WHERE media_id = $1",
                job_uuid["job_id"],
            )
            pk_dev_row = await conn.fetchrow(
                "SELECT id, user_id, tenant_key FROM backend.media_assets WHERE media_id = $1",
                job_non_uuid["job_id"],
            )
        assert pk_uuid_row is not None and pk_uuid_row["id"].version == 7
        assert str(pk_uuid_row["user_id"]) == uuid_tenant
        assert pk_dev_row is not None and pk_dev_row["id"].version == 7
        assert pk_dev_row["user_id"] is None
        assert pk_dev_row["tenant_key"] == non_uuid_tenant

        # 4. Read queries (including acquire_readonly in get_latest_unconsumed_for_session)
        unconsumed = await repo.get_latest_unconsumed_for_session(non_uuid_tenant, "main:dev_001")
        assert unconsumed == "https://cdn.example.com/mirror_capture.jpg"
        assert await repo.get_latest(non_uuid_tenant) == "https://cdn.example.com/mirror_capture.jpg"
        assert await repo.get_latest_for_message(uuid_tenant, "msg_uuid_01") == (
            "https://tos.volces.com/photos/selfie_uuid.jpg"
        )

        # 5. State transitions: uploaded -> queued -> running -> wait_external -> succeeded / failed
        await repo.mark_queued(
            job_uuid["job_id"],
            task_id="rt_task_01",
            queue_id="q_01",
            payload={"focus": "image_full"},
        )
        # Once queued, it is no longer 'uploaded' so unconsumed session lookup returns None
        assert await repo.get_latest_unconsumed_for_session(uuid_tenant, "app:sess_uuid") is None

        await repo.mark_running(job_uuid["job_id"])
        await repo.mark_wait_external(
            job_uuid["job_id"],
            external_job_id="ext_skin_01",
            response={"accepted": True},
        )
        await repo.mark_succeeded(
            job_uuid["job_id"],
            profile_id="prof_99",
            summary="T区轻度出油，两颊屏障稳定",
        )
        rec_ok = await repo.get_latest_succeeded_record_excluding(uuid_tenant)
        assert rec_ok is not None
        assert rec_ok["job_id"] == job_uuid["job_id"]
        assert rec_ok["status"] == "succeeded"

        await repo.mark_failed(job_non_uuid["job_id"], error="upstream_timeout")
        rec_fail = await repo.get_job_by_id(non_uuid_tenant, job_non_uuid["job_id"])
        assert rec_fail is not None
        assert rec_fail["status"] == "failed"
        assert rec_fail["last_error"] == "upstream_timeout"

        # 6. ADR-0001 Single-Writer: Agent privacy wipe cleans agent.* only and must NOT delete backend.media_assets
        # (backend.media_assets is deleted solely by Go mojing-backend account_wipe).
        monkeypatch.setenv("MOJING_AGENT_PROJECTION_TOKEN", "test_gw_secret_06")
        app = FastAPI()
        app.state.container = SimpleNamespace(db=db, redis=None)
        app.include_router(task_actions_router)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/internal/agent/privacy/wipe",
                headers={"X-Mojing-Internal-Token": "test_gw_secret_06"},
                json={"user_id": uuid_tenant, "tenant_key": uuid_tenant},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body.get("ok") is True or body.get("code") == 0

        async with db.acquire() as conn:
            rem_backend = await conn.fetchval(
                "SELECT count(*) FROM backend.media_assets WHERE tenant_key = $1 OR user_id::text = $1",
                uuid_tenant,
            )
            assert rem_backend == 2
            if legacy_reg is not None:
                rem_legacy = await conn.fetchval(
                    "SELECT count(*) FROM agent.agent_media_assets WHERE tenant_key = $1 OR user_id = $1",
                    uuid_tenant,
                )
                assert rem_legacy == 0
    finally:
        async with db.acquire() as conn:
            await conn.execute(
                "DELETE FROM backend.media_assets WHERE tenant_key IN ($1, $2) OR media_id = $3",
                uuid_tenant,
                non_uuid_tenant,
                legacy_media_id,
            )
            legacy_reg = await conn.fetchval("SELECT to_regclass('agent.agent_media_assets')")
            if legacy_reg is not None:
                await conn.execute(
                    "DELETE FROM agent.agent_media_assets WHERE tenant_key IN ($1, $2) OR media_id = $3",
                    uuid_tenant,
                    non_uuid_tenant,
                    legacy_media_id,
                )
            users_reg = await conn.fetchval("SELECT to_regclass('backend.users')")
            if users_reg is not None:
                await conn.execute("DELETE FROM backend.users WHERE id = $1::uuid", uuid_tenant)
        await db.close()
