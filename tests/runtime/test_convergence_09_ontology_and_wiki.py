"""Ticket 09 TDD: 个人安全本体（实库）、阅后即焚、级联撤销、皮肤百科 <= 350 字。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest

from Mojing.rag.ingest_worker import PersonalDocIngestWorker, _IngestJob
from Mojing.storage.safety_ontology_repo import (
    SafetyOntologyRepo,
    compile_skin_wiki_overview,
    extract_positive_safety_records,
)


class _PoolDBAdapter:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    def acquire(self):
        return self._pool.acquire()

    def acquire_readonly(self):
        return self._pool.acquire()


def _get_pg_dsn() -> str | None:
    import os

    return (
        os.getenv("AGENT_POSTGRES_DSN")
        or os.getenv("POSTGRES_DSN")
        or "postgres://mojing:mojing_local@127.0.0.1:5432/mojing_dev?sslmode=disable"
    )


def test_g_mem_01_ontology_positive_only_burn_file_and_cascade_delete(tmp_path: Path) -> None:
    dsn = _get_pg_dsn()

    async def _run() -> None:
        try:
            pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2, timeout=2.0)
        except Exception as exc:
            pytest.skip(f"PostgreSQL unavailable: {exc}")
            return

        uid = "00000000-0000-0000-0000-000000000909"
        doc_id = "doc-patch-909"
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM agent.user_safety_ontology WHERE user_id = $1", uid
                )

            repo = SafetyOntologyRepo(_PoolDBAdapter(pool))
            store = SimpleNamespace(
                upsert_document_chunks=AsyncMock(return_value=1),
                delete_tenant_data=AsyncMock(return_value=1),
            )
            worker = PersonalDocIngestWorker(store, safety_ontology_repo=repo)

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
            # 1. Temp file physically deleted immediately after ingest (burn-after-ingest)
            assert not patch_file.exists()

            # 2. Oral chat record coexists
            await repo.upsert_records(
                uid,
                [{"category": "allergen", "item_name": "水杨酸", "polarity": "positive"}],
                source_type="oral_chat",
                source_id="turn-1",
            )

            t0 = time.perf_counter()
            active = await repo.list_active(uid)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            assert elapsed_ms <= 350.0

            names = {r["item_name"] for r in active}
            assert "甲基异噻唑啉酮" in names
            assert "香料混合物" in names
            assert "硫酸镍" not in names
            assert "水杨酸" in names

            # 3. Deleting uploaded doc cascades ONLY personal_doc ontology records
            await worker.delete_doc(tenant_key=uid, doc_id=doc_id)
            after_del = await repo.list_active(uid)
            after_names = {r["item_name"] for r in after_del}
            assert "甲基异噻唑啉酮" not in after_names
            assert "香料混合物" not in after_names
            assert "水杨酸" in after_names
        finally:
            async with pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM agent.user_safety_ontology WHERE user_id = $1", uid
                )
            await pool.close()

    asyncio.run(_run())


def test_g_mem_02_skin_wiki_overview_strictly_le_350_chars() -> None:
    md = ""
    for i in range(25):
        md = compile_skin_wiki_overview(
            md,
            summary_points=[
                f"第{i}周测肤：屏障健康度稳步提升，T区水油平衡改善，面颊泛红明显减轻，建议继续温和保湿修护。"
            ],
        )
        assert len(md) <= 350, f"wiki exceeded 350 chars: {len(md)}"
    assert "第24周测肤" in md


def test_g_mem_01_extract_positive_safety_records_filters_negatives() -> None:
    text = "苯氧乙醇 阴性(-)\n对羟基苯甲酸酯 阳性(+)\n孕期：妊娠中"
    recs = extract_positive_safety_records(text)
    items = {(r["category"], r["item_name"]) for r in recs}
    assert ("allergen", "对羟基苯甲酸酯") in items
    assert ("pregnancy_lactation", "孕哺期") in items
    assert all("苯氧乙醇" not in item for _, item in items)
