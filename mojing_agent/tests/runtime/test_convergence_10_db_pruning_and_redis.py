"""Ticket 10 TDD: 零运行时 DDL、零已下线表引用、Redis 缓存/计数迁移验证。"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from Mojing.storage.action_usage_repo import ActionUsageRepository
from Mojing.storage.tenant_state_repo import TenantStateRepository


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, tuple[str, int | None]] = {}
        self.hashes: dict[str, dict[str, int]] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, key: str):
        item = self.kv.get(key)
        return item[0] if item else None

    async def set(self, key: str, val: str, ex: int | None = None):
        self.kv[key] = (val, ex)

    async def hincrby(self, key: str, field: str, inc: int):
        b = self.hashes.setdefault(key, {})
        b[field] = b.get(field, 0) + inc
        return b[field]

    async def expire(self, key: str, ttl: int):
        self.ttls[key] = ttl

    async def hgetall(self, key: str):
        return dict(self.hashes.get(key) or {})


def test_g_db_01_zero_runtime_ddl_and_zero_dropped_table_refs() -> None:
    mojing_dir = Path(__file__).resolve().parents[2] / "Mojing"
    ddl_pat = re.compile(r"\bCREATE\s+(?:TABLE|INDEX|UNIQUE\s+INDEX)\b", re.IGNORECASE)
    dropped = (
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
        "checkpoint_migrations",
        "skin_diary_outbox",
        "agent_document_versions",
        "agent_runtime_task_events",
        "agent_llm_prefix_caches",
        "agent_action_usage",
        "agent_subagent_artifacts",
        "agent_document_block_meta",
        "agent_user_state",
    )
    dropped_pat = re.compile(
        r"\b(?:public|agent)\.(?:" + "|".join(dropped) + r")\b",
        re.IGNORECASE,
    )
    for py_file in mojing_dir.rglob("*.py"):
        txt = py_file.read_text(encoding="utf-8")
        assert not ddl_pat.search(txt), f"Found runtime DDL in {py_file}"
        assert not dropped_pat.search(txt), f"Found dropped table ref in {py_file}"


def test_g_db_01_llm_cache_action_usage_tenant_state_use_redis() -> None:
    redis = _FakeRedis()

    async def _run() -> None:

        usage_repo = ActionUsageRepository(None, redis_client=redis)
        await usage_repo.incr_submitted("u-1", "device.capture")
        await usage_repo.incr_succeeded("u-1", "device.capture")
        counts = await usage_repo.get_counts("u-1", "device.capture")
        assert counts["submitted_count"] == 1 and counts["succeeded_count"] == 1
        assert len(redis.ttls) == 1

        state_repo = TenantStateRepository(None, redis_client=redis)
        await state_repo.update_state("u-1", {"journey_stage": "mature"})
        st = await state_repo.get_state("u-1")
        assert st["journey_stage"] == "mature"

    asyncio.run(_run())
