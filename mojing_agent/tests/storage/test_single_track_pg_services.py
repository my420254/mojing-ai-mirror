"""Ticket 02 TDD: 纯 PostgreSQL 单轨服务与存储层真实数据库集成及无 HTTP 旁路边界测试。"""

from __future__ import annotations

import json
from pathlib import Path
import uuid

import pytest

import Mojing
from Mojing.config import make_agent_postgres_kwargs
from Mojing.infra.uuid_utils import new_uuid7_str
from Mojing.services.deep_research import (
    DeepResearchServiceClient,
    ReportQueryError,
    compact_deep_research_content,
)
from Mojing.services.skin_diary import DiaryQueryError, SkinDiaryServiceClient
from Mojing.services.skin_processor import SkinProcessorProfileService
from Mojing.services.skincare_cabinet import (
    CabinetQueryError,
    SkincareCabinetServiceClient,
)
from Mojing.storage.postgres_database import PostgresDatabase
from Mojing.storage.session_repo import SessionRepository


def test_legacy_sqlite_and_http_dual_mode_shims_removed() -> None:
    storage_dir = Path(Mojing.__file__).resolve().parent / "storage"
    assert not (storage_dir / "database.py").exists()
    assert not (storage_dir / "runtime_task_repo.py").exists()

    assert not hasattr(SkincareCabinetServiceClient, "_request_json")
    assert not hasattr(SkinProcessorProfileService, "_get_service_contents")
    assert not hasattr(SkinProcessorProfileService, "_map_service_response")
    assert not hasattr(SessionRepository, "_pg_load_messages")
    assert not hasattr(SessionRepository, "_pg_append_messages")


@pytest.mark.asyncio
async def test_services_reject_missing_pg_database_explicitly() -> None:
    uid = new_uuid7_str()
    with pytest.raises((CabinetQueryError, ValueError, TypeError)):
        svc = SkincareCabinetServiceClient(db=None)  # type: ignore[arg-type]
        await svc.list_by_cabinet_scope(user_id=uid)

    with pytest.raises((DiaryQueryError, ValueError, TypeError)):
        diary_svc = SkinDiaryServiceClient(db=None)  # type: ignore[arg-type]
        await diary_svc.get_service_contents_by_request(
            task_id="t-1", user_id=uid, session_id="s-1", message_id="m-1"
        )

    with pytest.raises((ReportQueryError, ValueError, TypeError)):
        report_svc = DeepResearchServiceClient(db=None)  # type: ignore[arg-type]
        await report_svc.get_service_content(
            task_id="t-1", user_id=uid, session_id="s-1", message_id="m-1"
        )


@pytest.mark.asyncio
async def test_real_pg_single_track_services_and_session_repo_roundtrip() -> None:
    db = PostgresDatabase(**make_agent_postgres_kwargs())
    await db.connect()
    user_a = new_uuid7_str()
    user_b = new_uuid7_str()
    session_key = f"main:t02-{uuid.uuid4().hex[:10]}"
    task_skin = f"task-skin-{uuid.uuid4().hex[:8]}"
    task_diary = f"task-diary-{uuid.uuid4().hex[:8]}"
    task_report = f"task-report-{uuid.uuid4().hex[:8]}"
    analysis_id = f"sa_{uuid.uuid4().hex[:12]}"
    diary_id = f"sd_{uuid.uuid4().hex[:12]}"
    report_id = f"dr_{uuid.uuid4().hex[:12]}"

    try:
        async with db.acquire() as conn:
            for uid in (user_a, user_b):
                await conn.execute(
                    "INSERT INTO backend.users (id, status) VALUES ($1::uuid, 'active') ON CONFLICT (id) DO NOTHING",
                    uid,
                )
        # 1. SkincareCabinetServiceClient CRUD + 跨租户隔离
        cabinet = SkincareCabinetServiceClient(db=db)
        pid = await cabinet.save_researched_product(
            user_id=user_a,
            brand="Curel",
            product_name="润浸保湿滋养乳霜",
            category="面霜",
            core_efficacy=["保湿", "修护屏障"],
            core_ingredients=["神经酰胺功能物质", "蓝桉叶提取物"],
            specifications="40g",
        )
        assert isinstance(pid, str) and pid.startswith("prod_")
        assert await cabinet.get(product_id=pid, user_id=user_b) is None
        assert await cabinet.delete_product(user_id=user_b, product_id=pid) is False

        listed = await cabinet.list_by_cabinet_scope(user_id=user_a, scope="in_cabinet", limit=10)
        assert len(listed) == 1
        assert listed[0]["brand"] == "Curel"

        replaced = await cabinet.replace_product(
            user_id=user_a,
            old_product_id=pid,
            brand="La Roche-Posay",
            product_name="B5多效修复霜",
            spec="40ml",
            category="面霜",
        )
        assert replaced is not None
        new_pid = str(replaced["id"])
        assert new_pid != pid
        assert await cabinet.delete_product(user_id=user_a, product_id=new_pid) is True
        assert await cabinet.list_by_cabinet_scope(user_id=user_a, scope="in_cabinet", limit=10) == []

        # 2. SkinProcessorProfileService + SkinDiaryServiceClient + DeepResearchServiceClient 直读真实 PG
        async with db.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO backend.skin_analyses (
                    analysis_id, user_id, task_id, session_id, message_id,
                    overall_score, skin_type, summary, issues_json, radar_dimensions_json,
                    image_url, is_partial_face, payload_json
                ) VALUES (
                    $1, $2::uuid, $3, $4, 'm-1',
                    82, '混合偏干', '两颊轻微泛红，屏障需温和保湿',
                    '["泛红"]'::jsonb, '[{"name":"屏障健康度","score":76}]'::jsonb,
                    'https://cdn.example/skin.jpg', FALSE, '{}'::jsonb
                )
                """,
                analysis_id,
                user_a,
                task_skin,
                session_key,
            )
            await conn.execute(
                """
                INSERT INTO backend.skin_diaries (
                    diary_id, user_id, task_id, diary_date, summary, payload_json
                ) VALUES (
                    $1, $2::uuid, $3, CURRENT_DATE::text, '晚间温和修护方案',
                    $4::jsonb
                )
                """,
                diary_id,
                user_a,
                task_diary,
                json.dumps(
                    {
                        "summary": "晚间温和修护方案",
                        "content_date": "2026-12-02",
                        "morning_steps": ["温和洁面", "防晒"],
                        "evening_steps": ["氨基酸洁面", "神经酰胺面霜"],
                    },
                    ensure_ascii=False,
                ),
            )
            await conn.execute(
                """
                INSERT INTO backend.deep_reports (
                    report_id, user_id, task_id, title, summary, content_markdown, payload_json
                ) VALUES (
                    $1, $2::uuid, $3, '屏障修护深度报告', '重点减少过度清洁',
                    '# 屏障修护深度报告\n正文内容', '{}'::jsonb
                )
                """,
                report_id,
                user_a,
                task_report,
            )

        skin_svc = SkinProcessorProfileService(db)
        latest_skin = await skin_svc.get_latest(user_a)
        assert latest_skin is not None and latest_skin["profile_id"] == analysis_id
        pending_skin = await skin_svc.find_pending_for_request(
            tenant_key=user_a,
            task_id=task_skin,
            session_id=session_key,
            message_id="m-1",
        )
        assert pending_skin is not None and pending_skin["profile_id"] == analysis_id
        assert (
            await skin_svc.find_pending_for_request(
                tenant_key=user_b,
                task_id=task_skin,
                session_id=session_key,
                message_id="m-1",
            )
            is None
        )

        diary_svc = SkinDiaryServiceClient(db=db)
        diary_res = await diary_svc.get_latest_result_for_task(
            {
                "task_id": task_diary,
                "tenant_key": user_a,
                "payload": {"session_id": session_key, "message_id": "m-1"},
            },
            tenant_key=user_a,
        )
        assert diary_res is not None and diary_res["summary"] == "晚间温和修护方案"
        assert await diary_svc.get_latest_result_for_task(
            {
                "task_id": task_diary,
                "tenant_key": user_b,
                "payload": {"session_id": session_key, "message_id": "m-1"},
            },
            tenant_key=user_b,
        ) is None

        report_svc = DeepResearchServiceClient(db=db)
        report_raw = await report_svc.get_service_content(
            task_id=task_report,
            user_id=user_a,
            session_id=session_key,
            message_id="m-1",
        )
        assert report_raw is not None and report_raw["report_id"] == report_id
        compact = compact_deep_research_content(report_raw)
        assert compact["title"] == "屏障修护深度报告"
        assert "正文内容" in compact["content_markdown_preview"]

        # 3. SessionRepository 单轨 PG 消息读写与压缩锚点
        session_repo = SessionRepository(db)
        start_seq, count = await session_repo.append_messages(
            user_a,
            session_key,
            [
                {"role": "user", "content": "我的脸有点干"},
                {"role": "assistant", "content": "可以先做好温和保湿"},
            ],
            start_seq=0,
            last_consolidated=0,
        )
        assert (start_seq, count) == (0, 2)
        loaded_msgs, consolidated = await session_repo.load_messages(user_a, session_key)
        assert len(loaded_msgs) == 2 and consolidated == 0
        await session_repo.save_compression_state(
            user_a, session_key, cycle=2, summary_text="用户反馈面部偏干"
        )
        cycle, summary = await session_repo.load_compression_state(user_a, session_key)
        assert cycle == 2 and summary == "用户反馈面部偏干"
    finally:
        async with db.acquire() as conn:
            await conn.execute(
                "DELETE FROM backend.skincare_cabinet_products WHERE user_id = ANY($1::uuid[])",
                [user_a, user_b],
            )
            await conn.execute("DELETE FROM backend.skin_analyses WHERE analysis_id = $1", analysis_id)
            await conn.execute("DELETE FROM backend.skin_diaries WHERE diary_id = $1", diary_id)
            await conn.execute("DELETE FROM backend.deep_reports WHERE report_id = $1", report_id)
            await conn.execute("DELETE FROM agent.agent_messages WHERE session_id = $1", session_key)
            await conn.execute("DELETE FROM agent.agent_sessions WHERE session_id = $1", session_key)
            await conn.execute("DELETE FROM backend.users WHERE id = ANY($1::uuid[])", [user_a, user_b])
        await db.close()
