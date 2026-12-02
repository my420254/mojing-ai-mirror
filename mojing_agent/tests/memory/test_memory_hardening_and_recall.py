"""Ticket 05 TDD: MemoryKeeper PG transactional lock, near-duplicate merge, lexical recall & _touch anti-Matthew effect."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch
import uuid

import pytest

from Mojing.memory.keeper import MemoryKeeper
from Mojing.storage.memory_repo import AgentMemory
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
    return {"dsn": dsn, "min_size": 2, "max_size": 8}


def test_memory_keeper_has_no_static_topic_locks_dict() -> None:
    assert not hasattr(MemoryKeeper, "_topic_locks"), (
        "MemoryKeeper._topic_locks static dict must be deleted to prevent memory leak"
    )


@pytest.mark.asyncio
async def test_pg_advisory_lock_concurrent_updates_preserve_all_versions_and_touch_keeps_updated_at() -> None:
    db = PostgresDatabase(**_load_pg_kwargs())
    await db.connect()
    await ensure_agent_schema(db)
    tenant = f"test_mem05_{uuid.uuid4().hex[:10]}"
    try:
        # Orthogonal fake embeddings (384-dim matching agent_memory_entries schema)
        vec_dim = 384
        zero_tail = [0.0] * (vec_dim - 4)

        async def _controlled_encode(text: str):
            if "麦角硫因" in text:
                # Orthogonal to query vector if query vector is mocked differently below
                return [1.0, 0.0, 0.0, 0.0, *zero_tail]
            if "同义近邻A" in text or "防晒霜偏好" in text:
                return [0.0, 0.98, 0.198997, 0.0, *zero_tail]
            if "同义近邻B" in text or "日常防晒习惯" in text:
                return [0.0, 0.97, 0.243105, 0.0, *zero_tail]  # dot ~ 0.999 > 0.90
            return [0.0, 0.0, 0.8, 0.6, *zero_tail]

        with patch("Mojing.storage.memory_repo.aencode_semantic_text", side_effect=_controlled_encode):
            # 1. Concurrent updates across 6 separate MemoryKeeper instances (simulating multi-pod / stateless callers)
            await asyncio.gather(
                *[
                    MemoryKeeper(db, tenant_key=tenant).store_fact(
                        key="洁面偏好",
                        content=f"偏好氨基酸温和洁面版本-{i}",
                        description="洁面质地偏好",
                        memory_type="preference",
                    )
                    for i in range(6)
                ]
            )
            mem = AgentMemory(db, tenant_key=tenant)
            history = await mem.get_history("洁面偏好")
            active_rows = [h for h in history if h["state"] == "active"]
            outdated_rows = [h for h in history if h["state"] == "outdated"]
            assert len(active_rows) == 1
            assert len(outdated_rows) == 5, (
                f"Expected 5 serialized outdated snapshots without race loss, got {len(outdated_rows)}"
            )

            # 2. Mem0-style near-duplicate (>= 0.90 cosine) merges into existing active topic instead of splitting
            r1 = await MemoryKeeper(db, tenant_key=tenant).store_fact(
                key="防晒霜偏好",
                content="同义近邻A：通勤喜欢清爽成膜快的摇摇乐防晒",
                description="防晒质地",
                memory_type="preference",
            )
            assert r1.status in {"created", "updated"}
            r2 = await MemoryKeeper(db, tenant_key=tenant).store_fact(
                key="日常防晒习惯",
                content="同义近邻B：工作日通勤涂抹清爽不搓泥防晒乳",
                description="日常防晒偏好",
                memory_type="preference",
            )
            assert r2.key == "防晒霜偏好"
            assert r2.status == "updated"
            assert await mem.get_active("日常防晒习惯") is None

            # Exact record protection MUST remain unbreakable even under store_fact
            rejected = await MemoryKeeper(db, tenant_key=tenant).store_fact(
                key="cabinet:prod_1",
                content="篡改精确记录",
                memory_type="preference",
            )
            assert rejected.status == "rejected"
            assert rejected.reason == "exact_record_protected"

            # 3. Lexical SQL coarse recall: insert 95 filler rows with [0,0,0,1,...] and 1 rare-ingredient row
            #    with [1,0,0,0,...], then query with query_embedding=[0,0,0,1,...] so vector top-80 MISSES the rare row!
            await mem.store(
                "抗氧化精华实测",
                "用户使用0.5%麦角硫因次抛精华后肤色提亮明显且无刺痛",
                description="罕见成分实测记录",
                memory_type="preference",
                importance=2,
            )
            for idx in range(90):
                await mem.store(
                    f"filler_topic_{idx:03d}",
                    f"普通保湿补水日常护理记录 {idx}",
                    description="常规记录",
                    memory_type="chitchat",
                    importance=3,
                )

            recalled = await mem.retrieve(
                query="我之前用麦角硫因有什么反应",
                top_k=5,
                include_records=False,
                query_embedding=[0.0, 0.0, 0.0, 1.0, *zero_tail],
            )
            await mem.flush_pending_touches()
            assert any(it.key == "抗氧化精华实测" for it in recalled), (
                f"SQL lexical coarse recall failed to surface rare term; got {[it.key for it in recalled]}"
            )

            # 4. _touch MUST NOT mutate updated_at, and background empty-query as_section() MUST NOT inflate access_count
            async with db.acquire() as conn:
                backdated = await conn.fetchval("SELECT now() - interval '10 days'")
                await conn.execute(
                    """
                    UPDATE agent.agent_memory_entries
                    SET updated_at = $1, access_count = 3
                    WHERE user_id = $2 AND topic = '抗氧化精华实测' AND state = 'active'
                    """,
                    backdated,
                    tenant,
                )

            _ = await mem.as_section(query="", top_k=10)
            await mem.flush_pending_touches()
            async with db.acquire() as conn:
                row_after_bg = await conn.fetchrow(
                    """
                    SELECT updated_at, access_count
                    FROM agent.agent_memory_entries
                    WHERE user_id = $1 AND topic = '抗氧化精华实测' AND state = 'active'
                    """,
                    tenant,
                )
            assert row_after_bg["access_count"] == 3, "Empty-query as_section must not inflate access_count"
            assert abs((row_after_bg["updated_at"] - backdated).total_seconds()) < 1.0

            _ = await mem.retrieve(query="麦角硫因", top_k=5, include_records=False)
            await mem.flush_pending_touches()
            async with db.acquire() as conn:
                row_after_query = await conn.fetchrow(
                    """
                    SELECT updated_at, access_count, last_accessed_at
                    FROM agent.agent_memory_entries
                    WHERE user_id = $1 AND topic = '抗氧化精华实测' AND state = 'active'
                    """,
                    tenant,
                )
            assert row_after_query["access_count"] == 4
            assert row_after_query["last_accessed_at"] is not None
            assert abs((row_after_query["updated_at"] - backdated).total_seconds()) < 1.0, (
                "_touch must NEVER overwrite updated_at = now()"
            )
    finally:
        async with db.acquire() as conn:
            await conn.execute("DELETE FROM agent.agent_memory_entries WHERE user_id = $1", tenant)
        await db.close()


@pytest.mark.asyncio
async def test_mark_conflicted_and_resolve_conflict_reentrant_under_single_conn_pool() -> None:
    kwargs = _load_pg_kwargs()
    kwargs["min_size"] = 1
    kwargs["max_size"] = 1
    db = PostgresDatabase(**kwargs)
    await db.connect()
    tenant = f"test_mem_reent_{uuid.uuid4().hex[:10]}"
    try:
        zero_tail = [0.0] * 380
        with patch(
            "Mojing.storage.memory_repo.aencode_semantic_text",
            AsyncMock(return_value=[0.5, 0.5, 0.5, 0.5, *zero_tail]),
        ):
            mem = AgentMemory(db, tenant_key=tenant)
            await mem.store("烟酰胺耐受", "使用5%烟酰胺无不适", memory_type="skin")
            # Calling mark_conflicted & resolve_conflict inside topic_lock MUST reuse the bound tx connection
            # instead of acquiring a 2nd connection and deadlocking on max_size=1 pool or advisory lock!
            async def _reentrant_flow() -> None:
                async with mem.topic_lock("烟酰胺耐受"):
                    ok = await mem.mark_conflicted(
                        "烟酰胺耐受", "涂抹10%烟酰胺出现刺痛", reason="concentration_mismatch"
                    )
                    assert ok is True
                    await mem.resolve_conflict(
                        "烟酰胺耐受", "5%耐受但10%高浓度刺痛", description="烟酰胺浓度阈值"
                    )

            await asyncio.wait_for(_reentrant_flow(), timeout=3.0)
            active = await mem.get_active("烟酰胺耐受")
            assert active is not None
            assert active.content == "5%耐受但10%高浓度刺痛"
            history = await mem.get_history("烟酰胺耐受")
            outdated = [h for h in history if h["state"] == "outdated"]
            assert len(outdated) == 1
            assert outdated[0]["memory_id"].split(":hist:")[-1][12] == "7"
    finally:
        async with db.acquire() as conn:
            await conn.execute("DELETE FROM agent.agent_memory_entries WHERE user_id = $1", tenant)
        await db.close()
