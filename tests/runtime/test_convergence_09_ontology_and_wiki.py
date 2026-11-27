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

            # Write SKIN_NOTES.md and verify DocumentContextProvider injects both & strips expired items
            await doc_repo.set(
                uid,
                "SKIN_NOTES.md",
                "# 肤况演变与用妆反馈\n- 11/25 测肤：鼻翼黑头较上周减轻 [来源: report_1125]\n- 临时泛红 [expires_at=2020-01-01]",
            )
            spec_names = [s.doc_name for s in main_agent_document_specs()]
            assert "USER.md" in spec_names
            assert "SKIN_NOTES.md" in spec_names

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
            assert "11/25 测肤：鼻翼黑头较上周减轻" in combined
            assert "临时泛红" not in combined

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


def test_dream_apply_document_update_boundaries_and_safety_redline_guard() -> None:
    from Mojing.subagent.dream.tools import ApplyDocumentUpdateTool

    dsn = _get_pg_dsn()

    async def _run() -> None:
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2, timeout=3.0)
        uid = "00000000-0000-0000-0000-000000000910"
        invalidated: list[tuple[str, str]] = []

        class _SpyRedis:
            async def get(self, _k: str):
                return None

            async def set(self, _k: str, _v: str, ex: int | None = None):
                del ex
                return True

            async def delete(self, key: str):
                invalidated.append(("del", key))
                return 1

        doc_repo = DocumentRepository(_PoolDBAdapter(pool), redis_client=_SpyRedis())
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM agent.agent_documents WHERE user_id = $1", uid
                )

            await doc_repo.set(
                uid,
                "USER.md",
                "## identity\n\n昵称：小镜\n\n## skin\n\n- 酒精过敏 [来源: 斑贴报告 doc_1]\n- 孕哺期 [来源: 对话确认 | expires_at=2099-06-01]\n\n## Learned Skin Profile\n\n- 主要肤况：干敏",
            )
            invalidated.clear()

            tool = ApplyDocumentUpdateTool(document_repo=doc_repo, tenant_key=uid)

            # Boundary 1: missing evidence_refs -> rejected
            r_no_ev = await tool.execute(
                doc_name="SKIN_NOTES.md",
                content="- 肤况稳定",
                reason="整理近期趋势",
                evidence_refs={},
            )
            assert not r_no_ev.ok

            # Boundary 2: SKIN_NOTES.md > 800 chars (N+1 = 801) -> rejected; N = 800 -> accepted
            r_801 = await tool.execute(
                doc_name="SKIN_NOTES.md",
                content="测" * 801,
                reason="超长测试",
                evidence_refs={"task_ids": ["t-1"]},
            )
            assert not r_801.ok

            exact_800 = "# 肤况演变\n- " + ("稳" * (800 - len("# 肤况演变\n- ")))
            assert len(exact_800) == 800
            r_800 = await tool.execute(
                doc_name="SKIN_NOTES.md",
                content=exact_800,
                reason="刚好800字边界",
                evidence_refs={"task_ids": ["t-1"]},
            )
            assert r_800.ok
            assert await doc_repo.get(uid, "SKIN_NOTES.md") == exact_800
            assert any("SKIN_NOTES.md" in k for _, k in invalidated)

            # Boundary 3: Attempting to silently drop active [来源: ...] safety redline in USER.md##skin -> rejected unless superseded_redlines explicitly confirmed
            r_drop_redline = await tool.execute(
                doc_name="USER.md",
                section="skin",
                content="- 换季轻微干痒",
                reason="精简描述",
                evidence_refs={"ledger_ids": ["l-1"]},
            )
            assert not r_drop_redline.ok

            # Preserving active safety redlines while reconciling skin section -> accepted & Learned Skin Profile intact
            r_valid_user = await tool.execute(
                doc_name="USER.md",
                section="skin",
                content="- 酒精过敏 [来源: 斑贴报告 doc_1]\n- 孕哺期 [来源: 对话确认 | expires_at=2099-06-01]\n- 近期关注两颊换季泛红 [来源: 对话账本 l-1]",
                reason="合并两颊泛红关注并保留安全红线",
                evidence_refs={"ledger_ids": ["l-1"]},
            )
            assert r_valid_user.ok
            updated_user = await doc_repo.get(uid, "USER.md") or ""
            assert "酒精过敏" in updated_user
            assert "近期关注两颊换季泛红" in updated_user
            assert "## Learned Skin Profile" in updated_user
        finally:
            async with pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM agent.agent_documents WHERE user_id = $1", uid
                )
            await pool.close()

    asyncio.run(_run())
