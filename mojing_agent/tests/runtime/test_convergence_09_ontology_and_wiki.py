"""Ticket 1 TDD & Boundary Tests: 双 .md 活档案 (USER.md + SKIN_NOTES.md) 与 Dream 离线对账闭环。"""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest

from Mojing.context import providers as providers_mod
from Mojing.context.providers import (
    DocumentContextProvider,
    main_agent_document_specs,
)
from Mojing.context.types import ContextBuildContext
from Mojing.rag.ingest_worker import PersonalDocIngestWorker, _IngestJob
from Mojing.storage.document_repo import DocumentRepository


class _PoolDBAdapter:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    def acquire(self):
        return self._pool.acquire()

    def acquire_readonly(self, *, tenant_key: str | None = None):
        del tenant_key
        return self._pool.acquire()


def _get_pg_dsn() -> str:
    dsn = os.getenv("AGENT_POSTGRES_DSN") or os.getenv("POSTGRES_DSN")
    if dsn:
        return dsn
    env_file = Path(__file__).resolve().parents[2] / ".env"
    if env_file.exists():
        from dotenv import dotenv_values

        vals = dotenv_values(env_file)
        dsn = str(vals.get("AGENT_POSTGRES_DSN") or vals.get("POSTGRES_DSN") or "").strip()
        if dsn:
            return dsn
    pytest.skip("AGENT_POSTGRES_DSN is not configured")
    return ""


def test_fake_safety_ontology_removed_and_no_unittest_mock_in_providers() -> None:
    assert importlib.util.find_spec("Mojing.storage.safety_ontology_repo") is None
    src = inspect.getsource(providers_mod)
    assert "NonCallableMock" not in src
    assert "safety_ontology_repo" not in src


def test_dual_md_personal_doc_burn_cascade_and_ttl_filtering(tmp_path: Path) -> None:
    dsn = _get_pg_dsn()

    async def _run() -> None:
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2, timeout=3.0)
        uid = "00000000-0000-0000-0000-000000000909"
        doc_id = "doc-patch-909"
        fake_redis = SimpleNamespace(
            get=AsyncMock(return_value=None),
            set=AsyncMock(return_value=True),
            delete=AsyncMock(return_value=1),
        )
        doc_repo = DocumentRepository(_PoolDBAdapter(pool), redis_client=fake_redis)
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM agent.agent_documents WHERE user_id = $1", uid
                )

            await doc_repo.set(
                uid,
                "USER.md",
                "## identity\n\n昵称：测试用户\n\n## skin\n\n- 水杨酸不耐受 [来源: 对话确认]\n- 医美术后泛红期 [来源: 对话确认 | expires_at=2020-01-01]\n- 备孕期 [来源: 对话确认 | expires_at=2099-12-31]\n\n## Learned Skin Profile\n\n- 主要肤况：混油",
            )

            store = SimpleNamespace(
                upsert_document_chunks=AsyncMock(return_value=1),
                delete_tenant_data=AsyncMock(return_value=1),
            )
            worker = PersonalDocIngestWorker(store, document_repo=doc_repo)

            patch_file = tmp_path / "patch_test.txt"
            patch_file.write_text(
                "斑贴试验结果：\n"
                "甲基异噻唑啉酮 强阳性\n"
                "香料混合物 阳性(+)\n"
                "硫酸镍 阴性(-)\n",
                encoding="utf-8",
            )
            job = _IngestJob(
                doc_id=doc_id,
                tenant_key=uid,
                file_path=patch_file,
                doc_name="patch_test.txt",
                source_type="personal_doc",
                cleanup_file=True,
            )
            status = await worker.process_job(job)
            assert status.status == "ready"
            assert not patch_file.exists(), "temp file must be burned immediately after ingest"

            user_md = await doc_repo.get(uid, "USER.md") or ""
            assert "甲基异噻唑啉酮" in user_md
            assert "香料混合物" in user_md
            assert "硫酸镍" not in user_md
            assert "水杨酸不耐受" in user_md
            assert "## Learned Skin Profile" in user_md

            # Verify DocumentContextProvider injects USER.md only (SKIN_NOTES.md retired) & strips expired items
            await doc_repo.set(
                uid,
                "SKIN_NOTES.md",
                "# 肤况演变与用妆反馈\n- 11/25 测肤：鼻翼黑头较上周减轻 [来源: report_1125]",
            )
            spec_names = [s.doc_name for s in main_agent_document_specs()]
            assert "USER.md" in spec_names
            assert "SKIN_NOTES.md" not in spec_names

            provider = DocumentContextProvider(
                document_repo=doc_repo,
                specs=main_agent_document_specs(),
                source="main_agent",
            )
            sections = await provider.collect_dynamic_context(
                ContextBuildContext(tenant_key=uid, metadata={})
            )
            combined = "\n".join(s.content for s in sections)
            assert "甲基异噻唑啉酮" in combined
            assert "备孕期" in combined
            assert "医美术后泛红期" not in combined
            assert "11/25 测肤：鼻翼黑头较上周减轻" not in combined

            # Cascade delete personal_doc: removes only doc-patch-909 lines, preserves oral chat & Learned Skin Profile
            await worker.delete_doc(tenant_key=uid, doc_id=doc_id)
            user_md_after = await doc_repo.get(uid, "USER.md") or ""
            assert "甲基异噻唑啉酮" not in user_md_after
            assert "香料混合物" not in user_md_after
            assert "水杨酸不耐受" in user_md_after
            assert "## Learned Skin Profile" in user_md_after
        finally:
            async with pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM agent.agent_documents WHERE user_id = $1", uid
                )
            await pool.close()

    asyncio.run(_run())


def test_memory_keeper_supersede_returns_only_active_items() -> None:
    from Mojing.memory.keeper import MemoryKeeper

    async def _run() -> None:
        class _InMemStore:
            def __init__(self) -> None:
                self._tenant_key = "u_keeper"
                self._source = "main"
                self._items: dict[str, dict[str, str]] = {}

            async def get_active(self, key: str):
                from types import SimpleNamespace

                row = self._items.get(key)
                if not row or row["state"] != "active":
                    return None
                return SimpleNamespace(key=key, content=row["content"], description=row["desc"])

            async def store(self, key: str, content: str, *, description: str = "", **_kwargs):
                self._items[key] = {"content": content, "desc": description, "state": "active"}

            async def supersede(self, old_key: str, *, new_key: str = "") -> bool:
                del new_key
                row = self._items.get(old_key)
                if not row or row["state"] != "active":
                    return False
                row["state"] = "outdated"
                return True

            async def retrieve(self, **_kwargs):
                from types import SimpleNamespace

                return [
                    SimpleNamespace(key=k, content=v["content"], description=v["desc"])
                    for k, v in self._items.items()
                    if v["state"] == "active"
                ]

        keeper = MemoryKeeper(_InMemStore())
        await keeper.store_fact(key="retinol_tolerance", content="0.1% A醇耐受良好", memory_type="skin")
        out = await keeper.store_fact(
            key="pregnancy_redline",
            content="备孕期禁用视黄醇/A醇",
            memory_type="allergy",
            importance=5,
            conflict_topics=["retinol_tolerance"],
        )
        assert out.status == "updated"
        assert "retinol_tolerance" in out.superseded_keys
        active = await keeper.memory.retrieve(query="A醇")
        assert [item.key for item in active] == ["pregnancy_redline"]

    asyncio.run(_run())
