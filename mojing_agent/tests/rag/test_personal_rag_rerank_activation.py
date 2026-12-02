"""Ticket 05 TDD: PersonalRagStore single-user rerank activation (rerank_min_rows=2), readonly routing & one-shot schema init."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import inspect
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from Mojing.rag.personal_rag_store import PersonalRagStore


def _make_dual_pool_db(rows: list[dict]) -> tuple[MagicMock, dict[str, int]]:
    counters = {"rw": 0, "ro": 0}
    conn = MagicMock()
    conn.execute = AsyncMock()

    async def _fetch(sql: str, *_args):
        if "GROUP BY doc_id" in sql:
            return [
                {
                    "doc_id": "d1",
                    "doc_name": "斑贴试验单.pdf",
                    "source_type": "personal_doc",
                    "chunk_count": len(rows),
                    "updated_at": rows[0]["updated_at"] if rows else None,
                }
            ]
        return rows

    conn.fetch = AsyncMock(side_effect=_fetch)
    conn.fetchval = AsyncMock(return_value=bool(rows))

    class _CM:
        def __init__(self, kind: str) -> None:
            self._kind = kind

        async def __aenter__(self):
            counters[self._kind] += 1
            return conn

        async def __aexit__(self, *args):
            return None

    db = MagicMock()
    db.acquire = MagicMock(side_effect=lambda: _CM("rw"))
    db.acquire_readonly = MagicMock(side_effect=lambda **kw: _CM("ro"))
    return db, counters


def test_personal_rag_default_rerank_min_rows_is_2() -> None:
    sig = inspect.signature(PersonalRagStore.search)
    assert sig.parameters["rerank_min_rows"].default == 2


@pytest.mark.asyncio
async def test_single_user_small_pool_activates_cross_encoder_rerank_and_uses_readonly_pool() -> None:
    now = datetime(2026, 11, 25, 10, 0, tzinfo=UTC)
    # 4 chunks for a single user with moderate cosine (< 0.72): chunk c3 is the true semantic answer
    rows = [
        {
            "chunk_id": "c1",
            "source_type": "personal_doc",
            "doc_id": "d1",
            "doc_name": "斑贴试验单.pdf",
            "parent_id": "p1",
            "section_path": "阴性对照",
            "chunk_type": "table",
            "child_content": "凡士林基质对照 阴性(-)",
            "parent_content": "凡士林基质对照 阴性(-)",
            "metadata_json": "{}",
            "updated_at": now,
            "vec_score": 0.61,
            "fts_score": 0.2,
            "trgm_score": 0.1,
        },
        {
            "chunk_id": "c2",
            "source_type": "personal_doc",
            "doc_id": "d1",
            "doc_name": "斑贴试验单.pdf",
            "parent_id": "p2",
            "section_path": "香料混剂",
            "chunk_type": "table",
            "child_content": "香料混合物I 弱阳性(+)",
            "parent_content": "香料混合物I 弱阳性(+)",
            "metadata_json": "{}",
            "updated_at": now,
            "vec_score": 0.60,
            "fts_score": 0.2,
            "trgm_score": 0.1,
        },
        {
            "chunk_id": "c3",
            "source_type": "personal_doc",
            "doc_id": "d1",
            "doc_name": "斑贴试验单.pdf",
            "parent_id": "p3",
            "section_path": "防腐剂阳性项",
            "chunk_type": "table",
            "child_content": "甲基异噻唑啉酮 MIT 强阳性(+++) 严禁接触含该防腐剂驻留产品",
            "parent_content": "甲基异噻唑啉酮 MIT 强阳性(+++) 严禁接触含该防腐剂驻留产品",
            "metadata_json": "{}",
            "updated_at": now,
            "vec_score": 0.58,
            "fts_score": 0.2,
            "trgm_score": 0.1,
        },
    ]
    db, counters = _make_dual_pool_db(rows)
    store = PersonalRagStore(db)

    # Cross-encoder gives strong positive logit (+4.5) to c3 and negative logits (-2.0) to c1/c2
    async def _fake_rerank(_q: str, texts: list[str]) -> list[float]:
        return [4.5 if "甲基异噻唑啉酮" in t else -2.0 for t in texts]

    with (
        patch("Mojing.rag.personal_rag_store.aembed_query", new=AsyncMock(return_value=[0.1] * 1024)),
        patch("Mojing.rag.personal_rag_store.arerank_texts", side_effect=_fake_rerank) as spy_rerank,
    ):
        res1, res2 = await asyncio.gather(
            store.search(tenant_key="u-single", query="我对哪种防腐剂强阳性过敏", top_k=2),
            store.search(tenant_key="u-single", query="我对哪种防腐剂强阳性过敏", top_k=2),
        )
        docs = await store.list_tenant_docs(tenant_key="u-single")

    assert spy_rerank.await_count == 2
    assert res1.hits[0].chunk_id == "c3"
    assert res2.hits[0].chunk_id == "c3"
    assert "rerank_score" in res1.hits[0].metadata
    # Read paths (search + list_tenant_docs) must route to acquire_readonly, zero hot-path rw DDL acquires!
    assert counters["ro"] >= 4
    assert counters["rw"] == 0
    assert isinstance(docs, list)
