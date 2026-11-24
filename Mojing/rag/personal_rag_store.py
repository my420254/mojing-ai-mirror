"""严格租户隔离的个人知识库存储(pgvector + BM25 + 时间衰减 RRF + 父子分块)。"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from Mojing.infra.llm_obs import observe_rag_rerank
from Mojing.rag.doc_ingestion import ParentChildChunk
from Mojing.rag.embedder import (
    EMBED_DIMS,
    aembed_query,
    aembed_texts,
    arerank_texts,
    rrf_fuse,
    vector_literal,
)
from Mojing.rag.query_expander import (
    expand_query,
    extract_self_query_constraints,
    score_self_query_match,
)
from Mojing.rag.zh_tokenizer import (
    SegmentedBM25,
    build_or_tsquery,
    segmented_lexical_coverage,
    tokenize_for_tsvector,
)

_DDL_STATEMENTS = (
    "CREATE EXTENSION IF NOT EXISTS vector;",
    "CREATE EXTENSION IF NOT EXISTS pg_trgm;",
    f"""
    CREATE TABLE IF NOT EXISTS agent.personal_rag_chunks (
        chunk_id TEXT PRIMARY KEY,
        tenant_key TEXT NOT NULL,
        source_type TEXT NOT NULL,
        doc_id TEXT NOT NULL,
        doc_name TEXT NOT NULL DEFAULT '',
        parent_id TEXT NOT NULL,
        section_path TEXT NOT NULL DEFAULT '',
        chunk_type TEXT NOT NULL DEFAULT 'text',
        child_content TEXT NOT NULL,
        parent_content TEXT NOT NULL,
        metadata_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
        embedding vector({EMBED_DIMS}),
        search_tsv tsvector,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );
    """,
    "ALTER TABLE agent.personal_rag_chunks ADD COLUMN IF NOT EXISTS search_tsv tsvector;",
    """
    CREATE INDEX IF NOT EXISTS idx_personal_rag_tenant_source
    ON agent.personal_rag_chunks (tenant_key, source_type, updated_at DESC);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_personal_rag_embedding_hnsw
    ON agent.personal_rag_chunks USING hnsw (embedding vector_cosine_ops);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_personal_rag_tsv_gin
    ON agent.personal_rag_chunks USING gin (search_tsv);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_personal_rag_trgm_gin
    ON agent.personal_rag_chunks USING gin (child_content gin_trgm_ops);
    """,
    """
    UPDATE agent.personal_rag_chunks
    SET search_tsv = to_tsvector(
        'simple',
        coalesce(doc_name, '') || ' ' || coalesce(section_path, '') || ' ' || child_content
    )
    WHERE search_tsv IS NULL;
    """,
)


@dataclass(frozen=True)
class PersonalRagHit:
    """''PersonalRagStore'' 返回的按父节点去重后的完整父章节命中结果。"""

    chunk_id: str
    parent_id: str
    source_type: str
    doc_id: str
    doc_name: str
    section_path: str
    chunk_type: str
    content: str  # 完整的父章节原文或完整 Markdown 表格内容
    matched_child: str
    rrf_score: float
    vec_score: float
    bm25_score: float
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PersonalRagResult:
    """携带 Agentic 自检置信度分级的混合检索结果(用于纠错与拒识降级决策)。"""

    hits: list[PersonalRagHit]
    confidence: str  # 检索置信度等级："high" | "medium" | "low"
    top_vec_score: float
    top_rrf_score: float


from Mojing.infra.json_utils import parse_json_dict as _parse_json


def _sigmoid(x: float) -> float:
    import math

    if x >= 20:
        return 1.0
    if x <= -20:
        return 0.0
    return 1.0 / (1.0 + math.exp(-x))


def _row_float(row: Any, key: str, default: float = 0.0) -> float:
    try:
        val = row[key]
        return float(val) if val is not None else default
    except (KeyError, IndexError, TypeError, ValueError):
        return default


def _assess_confidence(hits: Sequence[PersonalRagHit], *, query: str = "") -> str:
    if not hits:
        return "low"
    top = hits[0]
    rerank_s = float(top.metadata.get("rerank_score", -1.0)) if top.metadata else -1.0
    q_cov = (
        segmented_lexical_coverage(
            query, f"{top.doc_name} {top.section_path} {top.matched_child} {top.content}"
        )
        if str(query or "").strip()
        else 1.0
    )
    # 校准后的 CRAG 准入门控：拦截“中等余弦相似度但临床/领域词面几乎无重合”的伪命中结果
    if str(query or "").strip() and q_cov < 0.15 and top.vec_score < 0.65 and rerank_s < 0.55:
        return "low"
    if rerank_s >= 0.0:
        if top.vec_score >= 0.60 or (
            top.vec_score >= 0.48 and (rerank_s >= 0.40 or q_cov >= 0.25)
        ):
            return "high"
        if top.vec_score >= 0.48 or rerank_s >= 0.25:
            return "medium"
        return "low"
    if top.vec_score >= 0.62 or (
        top.vec_score >= 0.50 and (q_cov >= 0.20 or top.bm25_score >= 0.35)
    ):
        return "high"
    if top.vec_score >= 0.50 or q_cov >= 0.18 or (top.vec_score == 0.0 and top.bm25_score >= 0.6):
        return "medium"
    return "low"


class PersonalRagStore:
    """按租户隔离的 PostgreSQL pgvector + BM25 + 时间衰减 RRF 存储，承载个人上传文档与长期记忆片段。"""

    def __init__(self, db: Any) -> None:
        self._db = db
        self._schema_ready = False

    async def ensure_schema(self) -> None:
        if self._schema_ready or self._db is None:
            return
        async with self._db.acquire() as conn:
            for stmt in _DDL_STATEMENTS:
                await conn.execute(stmt)
        self._schema_ready = True

    async def upsert_document_chunks(
        self,
        *,
        tenant_key: str,
        chunks: Sequence[ParentChildChunk],
        source_type: str = "personal_doc",
        recorded_at: datetime | None = None,
    ) -> int:
        """为单个租户对父子分块生成向量并幂等写入(upsert)个人知识库。"""
        tkey = str(tenant_key or "").strip()
        if not tkey or not chunks:
            return 0
        await self.ensure_schema()

        ts = recorded_at or datetime.now(UTC)
        embeddings = await aembed_texts([c.child_content for c in chunks])
        records = []
        for chunk, vec in zip(chunks, embeddings):
            scoped_chunk_id = hashlib.sha256(
                f"{tkey}|{source_type}|{chunk.chunk_id}".encode()
            ).hexdigest()[:28]
            scoped_parent_id = hashlib.sha256(
                f"{tkey}|{source_type}|{chunk.parent_id}".encode()
            ).hexdigest()[:28]
            tsv_text = tokenize_for_tsvector(
                f"{chunk.doc_name} {chunk.section_path} {chunk.child_content}"
            )
            records.append(
                (
                    scoped_chunk_id,
                    tkey,
                    source_type,
                    chunk.doc_id,
                    chunk.doc_name,
                    scoped_parent_id,
                    chunk.section_path,
                    chunk.chunk_type,
                    chunk.child_content,
                    chunk.parent_content,
                    json.dumps(chunk.metadata or {}, ensure_ascii=False, default=str),
                    vector_literal(vec),
                    ts,
                    tsv_text,
                )
            )
        async with self._db.acquire() as conn:
            await conn.executemany(
                """
                INSERT INTO agent.personal_rag_chunks (
                    chunk_id, tenant_key, source_type, doc_id, doc_name,
                    parent_id, section_path, chunk_type,
                    child_content, parent_content, metadata_json, embedding,
                    created_at, updated_at, search_tsv
                )
                VALUES (
                    $1, $2, $3, $4, $5,
                    $6, $7, $8,
                    $9, $10, $11::jsonb, $12::vector,
                    $13, $13, to_tsvector('simple', $14)
                )
                ON CONFLICT (chunk_id) DO UPDATE SET
                    doc_name = EXCLUDED.doc_name,
                    section_path = EXCLUDED.section_path,
                    chunk_type = EXCLUDED.chunk_type,
                    child_content = EXCLUDED.child_content,
                    parent_content = EXCLUDED.parent_content,
                    metadata_json = EXCLUDED.metadata_json,
                    embedding = EXCLUDED.embedding,
                    search_tsv = EXCLUDED.search_tsv,
                    updated_at = EXCLUDED.updated_at
                """,
                records,
            )
        return len(chunks)

    async def upsert_memory_entry(
        self,
        *,
        tenant_key: str,
        topic: str,
        description: str,
        content: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """将单条个人长期记忆条目索引写入当前租户的语义 RAG 存储。"""
        tkey = str(tenant_key or "").strip()
        if not tkey or not str(content or "").strip():
            return
        doc_id = hashlib.sha256(f"mem|{tkey}|{topic}".encode()).hexdigest()[:20]
        full_text = f"[{topic}] {description}\n{content}".strip()
        chunk = ParentChildChunk(
            chunk_id=f"{doc_id}_c0",
            doc_id=doc_id,
            doc_name=f"memory:{topic}",
            parent_id=f"{doc_id}_p0",
            section_path=topic,
            chunk_type="text",
            child_content=full_text,
            parent_content=full_text,
            metadata={"topic": topic, "description": description, **(metadata or {})},
        )
        await self.upsert_document_chunks(
            tenant_key=tkey,
            chunks=[chunk],
            source_type="personal_memory",
        )

    async def delete_tenant_data(
        self, *, tenant_key: str, doc_id: str | None = None
    ) -> int:
        """严格按 ''tenant_key'' 作用域删除所有知识分块并输出合规审计日志。"""
        tkey = str(tenant_key or "").strip()
        if not tkey:
            return 0
        await self.ensure_schema()
        async with self._db.acquire() as conn:
            if doc_id:
                res = await conn.execute(
                    "DELETE FROM agent.personal_rag_chunks WHERE tenant_key = $1 AND doc_id = $2",
                    tkey,
                    doc_id,
                )
            else:
                res = await conn.execute(
                    "DELETE FROM agent.personal_rag_chunks WHERE tenant_key = $1",
                    tkey,
                )
        deleted = 0
        if isinstance(res, str) and res.startswith("DELETE "):
            try:
                deleted = int(res.split()[-1])
            except Exception:
                deleted = 0
        from loguru import logger

        logger.info(
            "AUDIT personal_rag_delete tenant={} doc_id={} deleted_chunks={}",
            tkey,
            doc_id or "*",
            deleted,
        )
        return deleted

    async def delete_document(
        self, *, tenant_key: str, doc_id: str | None = None
    ) -> int:
        """''delete_tenant_data'' 的向后兼容别名方法。"""
        return await self.delete_tenant_data(tenant_key=tenant_key, doc_id=doc_id)


    async def list_tenant_docs(self, *, tenant_key: str) -> list[dict[str, Any]]:
        """列出当前租户名下已上传或已索引的个人文档列表，严格隔离防止跨租户越权可见。"""
        tkey = str(tenant_key or "").strip()
        if not tkey or self._db is None:
            return []
        await self.ensure_schema()
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT doc_id, doc_name, source_type,
                       count(*) AS chunk_count,
                       max(updated_at) AS updated_at
                FROM agent.personal_rag_chunks
                WHERE tenant_key = $1
                GROUP BY doc_id, doc_name, source_type
                ORDER BY max(updated_at) DESC
                """,
                tkey,
            )
        return [
            {
                "doc_id": str(r["doc_id"]),
                "doc_name": str(r["doc_name"]),
                "source_type": str(r["source_type"]),
                "chunk_count": int(r["chunk_count"]),
                "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
            }
            for r in rows
        ]

    async def _agentic_constraint_recall(
        self,
        *,
        tenant_key: str,
        vec_lit: str,
        source_types: Sequence[str] | None,
        sq: Any,
        limit_k: int,
    ) -> list[Any]:
        """当首轮候选未能满足 Self-Query 约束时触发的分解式 PostgreSQL 兜底召回通道。"""
        focus_tsq = build_or_tsquery(sq.focus_query, max_terms=12) if sq.focus_query else ""
        if not focus_tsq and not sq.doc_like_patterns:
            return []

        params: list[Any] = [tenant_key, vec_lit]
        source_sql = ""
        if source_types:
            clean_types = [str(s).strip() for s in source_types if str(s).strip()]
            if clean_types:
                params.append(clean_types)
                source_sql = f"AND source_type = ANY(${len(params)}::text[])"

        predicates: list[str] = []
        if sq.doc_like_patterns:
            params.append(list(sq.doc_like_patterns))
            p_idx = len(params)
            predicates.append(
                f"(doc_name ILIKE ANY(${p_idx}::text[]) OR child_content ILIKE ANY(${p_idx}::text[]))"
            )
        tsq_rank_expr = "0.0"
        if focus_tsq:
            params.append(focus_tsq)
            t_idx = len(params)
            predicates.append(
                f"COALESCE(search_tsv, to_tsvector('simple', child_content)) @@ to_tsquery('simple', ${t_idx})"
            )
            tsq_rank_expr = (
                f"ts_rank_cd(COALESCE(search_tsv, to_tsvector('simple', child_content)), "
                f"to_tsquery('simple', ${t_idx}), 32)"
            )

        if not predicates:
            return []
        params.append(max(24, limit_k * 5))
        lim_idx = len(params)
        sql = f"""
            SELECT
                chunk_id, source_type, doc_id, doc_name, parent_id,
                section_path, chunk_type, child_content, parent_content,
                metadata_json, updated_at,
                CASE WHEN embedding IS NOT NULL
                     THEN 1.0 - (embedding <=> $2::vector)
                     ELSE 0.0 END AS vec_score,
                {tsq_rank_expr} AS fts_score,
                0.0 AS trgm_score
            FROM agent.personal_rag_chunks
            WHERE tenant_key = $1
              {source_sql}
              AND ({' OR '.join(predicates)})
            ORDER BY vec_score DESC, updated_at DESC
            LIMIT ${lim_idx}
        """
        async with self._db.acquire() as conn:
            return list(await conn.fetch(sql, *params))

    async def search(
        self,
        *,
        tenant_key: str,
        query: str,
        source_types: Sequence[str] | None = None,
        top_k: int = 3,
        candidate_limit: int = 200,
        rerank_min_rows: int = 200,
        max_total_chars: int = 3000,
    ) -> PersonalRagResult:
        """执行三路混合检索(pgvector + BM25 + 时效衰减 RRF)及 Agentic Self-Query 二次精炼。"""
        tkey = str(tenant_key or "").strip()
        q = str(query or "").strip()
        if not tkey or not q or self._db is None:
            return PersonalRagResult(
                hits=[], confidence="low", top_vec_score=0.0, top_rrf_score=0.0
            )

        await self.ensure_schema()
        async with self._db.acquire() as conn:
            has_tenant_chunks = await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM agent.personal_rag_chunks WHERE tenant_key = $1)",
                tkey,
            )
        if not has_tenant_chunks:
            return PersonalRagResult(
                hits=[], confidence="low", top_vec_score=0.0, top_rrf_score=0.0
            )
        sq = extract_self_query_constraints(q)
        sem_q, lex_q = expand_query(q)
        q_vec = await aembed_query(sem_q)
        vec_lit = vector_literal(q_vec)

        params: list[Any] = [tkey, vec_lit]
        source_filter_sql = ""
        if source_types:
            clean_types = [str(s).strip() for s in source_types if str(s).strip()]
            if clean_types:
                params.append(clean_types)
                source_filter_sql = f"AND source_type = ANY(${len(params)}::text[])"

        # PostgreSQL 引擎级混合召回：pgvector HNSW 稠密向量 + GIN tsvector 全文检索 + pg_trgm 三元组模糊匹配
        tsq = build_or_tsquery(lex_q)
        raw_lex = re.sub(r"\s+", " ", lex_q).strip()[:120] or q[:120]
        lim = max(top_k * 5, candidate_limit)
        params.append(lim)
        limit_idx = len(params)

        if tsq:
            params.append(tsq)
            tsq_idx = len(params)
            params.append(raw_lex)
            trgm_idx = len(params)
            sql = f"""
                WITH vec_candidates AS (
                    SELECT
                        chunk_id, source_type, doc_id, doc_name, parent_id,
                        section_path, chunk_type, child_content, parent_content,
                        metadata_json, updated_at,
                        CASE WHEN embedding IS NOT NULL
                             THEN 1.0 - (embedding <=> $2::vector)
                             ELSE 0.0 END AS vec_score,
                        ts_rank_cd(
                            COALESCE(search_tsv, to_tsvector('simple', child_content)),
                            to_tsquery('simple', ${tsq_idx}),
                            32
                        ) AS fts_score,
                        word_similarity(${trgm_idx}::text, section_path || ' ' || child_content) AS trgm_score
                    FROM agent.personal_rag_chunks
                    WHERE tenant_key = $1
                      {source_filter_sql}
                    ORDER BY vec_score DESC, updated_at DESC
                    LIMIT ${limit_idx}
                ),
                fts_candidates AS (
                    SELECT
                        chunk_id, source_type, doc_id, doc_name, parent_id,
                        section_path, chunk_type, child_content, parent_content,
                        metadata_json, updated_at,
                        CASE WHEN embedding IS NOT NULL
                             THEN 1.0 - (embedding <=> $2::vector)
                             ELSE 0.0 END AS vec_score,
                        ts_rank_cd(
                            COALESCE(search_tsv, to_tsvector('simple', child_content)),
                            to_tsquery('simple', ${tsq_idx}),
                            32
                        ) AS fts_score,
                        word_similarity(${trgm_idx}::text, section_path || ' ' || child_content) AS trgm_score
                    FROM agent.personal_rag_chunks
                    WHERE tenant_key = $1
                      {source_filter_sql}
                      AND (
                        COALESCE(search_tsv, to_tsvector('simple', child_content))
                            @@ to_tsquery('simple', ${tsq_idx})
                        OR word_similarity(${trgm_idx}::text, section_path || ' ' || child_content) >= 0.25
                      )
                    ORDER BY fts_score DESC, updated_at DESC
                    LIMIT ${limit_idx}
                ),
                combined AS (
                    SELECT * FROM vec_candidates
                    UNION
                    SELECT * FROM fts_candidates
                )
                SELECT
                    chunk_id, source_type, doc_id, doc_name, parent_id,
                    section_path, chunk_type, child_content, parent_content,
                    metadata_json, updated_at, vec_score, fts_score, trgm_score
                FROM combined
            """
        else:
            sql = f"""
                SELECT
                    chunk_id, source_type, doc_id, doc_name, parent_id,
                    section_path, chunk_type, child_content, parent_content,
                    metadata_json, updated_at,
                    CASE WHEN embedding IS NOT NULL
                         THEN 1.0 - (embedding <=> $2::vector)
                         ELSE 0.0 END AS vec_score,
                    0.0 AS fts_score,
                    0.0 AS trgm_score
                FROM agent.personal_rag_chunks
                WHERE tenant_key = $1
                  {source_filter_sql}
                ORDER BY vec_score DESC, updated_at DESC
                LIMIT ${limit_idx}
            """

        async with self._db.acquire() as conn:
            rows = list(await conn.fetch(sql, *params))

        # 当首轮候选结果未满足 Self-Query 解析出的日期或分面约束时，触发 Agentic 第二轮分解重试召回
        if sq.has_constraints and rows:
            prelim_top = sorted(
                rows,
                key=lambda r: _row_float(r, "vec_score") + 0.5 * _row_float(r, "fts_score"),
                reverse=True,
            )[:8]
            has_satisfying = any(
                score_self_query_match(
                    sq, f"{r['doc_name']} {r['section_path']} {str(r['child_content'])[:600]}"
                )[1]
                for r in prelim_top
            )
            if not has_satisfying:
                retry_rows = await self._agentic_constraint_recall(
                    tenant_key=tkey,
                    vec_lit=vec_lit,
                    source_types=source_types,
                    sq=sq,
                    limit_k=top_k,
                )
                if retry_rows:
                    observe_rag_rerank("agentic_self_query_retry")
                    seen_cids = {str(r["chunk_id"]) for r in rows}
                    for rr in retry_rows:
                        if str(rr["chunk_id"]) not in seen_cids:
                            seen_cids.add(str(rr["chunk_id"]))
                            rows.append(rr)

        if not rows:
            return PersonalRagResult(
                hits=[], confidence="low", top_vec_score=0.0, top_rrf_score=0.0
            )

        docs_for_bm25 = [f"{r['doc_name']} {r['section_path']} {r['child_content']}" for r in rows]
        seg_bm25_scores = SegmentedBM25(docs_for_bm25).scores(lex_q)
        db_fts_scores = [_row_float(r, "fts_score") for r in rows]
        db_trgm_scores = [_row_float(r, "trgm_score") for r in rows]
        bm25_scores = [
            round((2.0 * fts) + trgm + (0.25 * sbm if (fts == 0.0 and trgm == 0.0) else 0.1 * sbm), 6)
            for fts, trgm, sbm in zip(db_fts_scores, db_trgm_scores, seg_bm25_scores)
        ]

        # 汇总各路召回的有序排名列表，准备执行 RRF 融合
        by_vec = sorted(
            range(len(rows)),
            key=lambda i: float(rows[i]["vec_score"] or 0.0),
            reverse=True,
        )
        by_bm25 = sorted(
            range(len(rows)), key=lambda i: float(bm25_scores[i]), reverse=True
        )
        now_utc = datetime.now(UTC)
        by_recency = sorted(
            range(len(rows)),
            key=lambda i: rows[i]["updated_at"] or now_utc,
            reverse=True,
        )

        # 三路混合 RRF 融合：综合 pgvector HNSW 排名、PG 全文/领域分词稀疏排名与时间衰减先验
        rrf_scores = rrf_fuse(
            [
                [str(rows[i]["chunk_id"]) for i in by_vec],
                [str(rows[i]["chunk_id"]) for i in by_bm25 if bm25_scores[i] > 0.0],
                [str(rows[i]["chunk_id"]) for i in by_recency],
            ],
            weights=[1.0, 0.75, 0.10],
            k=30,
        )

        # 按 parent_id 对命中分块去重，确保 Agent 仅收到每个完整父章节或表格一次
        best_by_parent: dict[str, PersonalRagHit] = {}
        sq_adjs_by_parent: dict[str, float] = {}
        for idx, r in enumerate(rows):
            cid = str(r["chunk_id"])
            pid = str(r["parent_id"])
            vec_s = float(r["vec_score"] or 0.0)
            bm25_s = float(bm25_scores[idx])
            blob_text = f"{r['doc_name']} {r['section_path']} {r['child_content']}"
            overlap_bonus = 0.045 * segmented_lexical_coverage(lex_q, blob_text)
            sq_adj, _ = score_self_query_match(sq, f"{blob_text} {str(r['parent_content'])[:500]}")
            total_s = rrf_scores.get(cid, 0.0) + overlap_bonus + sq_adj
            meta = _parse_json(r["metadata_json"])
            if r["updated_at"] is not None:
                meta.setdefault("updated_at", r["updated_at"].isoformat())

            prev = best_by_parent.get(pid)
            if prev is None or total_s > prev.rrf_score:
                sq_adjs_by_parent[pid] = sq_adj
                best_by_parent[pid] = PersonalRagHit(
                    chunk_id=cid,
                    parent_id=pid,
                    source_type=str(r["source_type"]),
                    doc_id=str(r["doc_id"]),
                    doc_name=str(r["doc_name"]),
                    section_path=str(r["section_path"]),
                    chunk_type=str(r["chunk_type"]),
                    content=str(r["parent_content"]),
                    matched_child=str(r["child_content"]),
                    rrf_score=round(total_s, 6),
                    vec_score=round(vec_s, 4),
                    bm25_score=round(bm25_s, 4),
                    metadata=meta,
                )

        ranked_hits = sorted(
            best_by_parent.values(), key=lambda h: h.rrf_score, reverse=True
        )[: min(max(top_k * 2, 6), 8)]
        # 自适应 Cross-Encoder 重排门控：候选池过小或首位胜出分数已高度明确时跳过精排以节省延迟
        if ranked_hits:
            if len(rows) < rerank_min_rows:
                observe_rag_rerank("skipped_small_pool")
            elif (
                len(ranked_hits) >= 2
                and (
                    ranked_hits[0].vec_score >= 0.72
                    or (
                        ranked_hits[0].vec_score >= 0.62
                        and (ranked_hits[0].rrf_score - ranked_hits[1].rrf_score) >= 0.008
                    )
                )
            ):
                observe_rag_rerank("skipped_high_confidence")
            else:
                try:
                    rerank_inputs = [
                        f"{h.doc_name} {h.section_path} {h.matched_child}".strip() or h.content[:400]
                        for h in ranked_hits
                    ]
                    raw_scores = await arerank_texts(q, rerank_inputs)
                    if len(raw_scores) == len(ranked_hits) and any(
                        s != 0.0 for s in raw_scores
                    ):
                        observe_rag_rerank("executed")
                        max_rrf = (
                            max((h.rrf_score for h in ranked_hits), default=1.0) or 1.0
                        )
                        rescored: list[PersonalRagHit] = []
                        for hit, raw_s in zip(ranked_hits, raw_scores):
                            rerank_norm = _sigmoid(float(raw_s))
                            rrf_norm = max(0.0, hit.rrf_score) / max_rrf if max_rrf > 0 else 0.0
                            sq_delta = 2.0 * sq_adjs_by_parent.get(hit.parent_id, 0.0)
                            blended = round(0.50 * rerank_norm + 0.50 * rrf_norm + sq_delta, 6)
                            rescored.append(
                                PersonalRagHit(
                                    chunk_id=hit.chunk_id,
                                    parent_id=hit.parent_id,
                                    source_type=hit.source_type,
                                    doc_id=hit.doc_id,
                                    doc_name=hit.doc_name,
                                    section_path=hit.section_path,
                                    chunk_type=hit.chunk_type,
                                    content=hit.content,
                                    matched_child=hit.matched_child,
                                    rrf_score=blended,
                                    vec_score=hit.vec_score,
                                    bm25_score=hit.bm25_score,
                                    metadata={
                                        **hit.metadata,
                                        "rerank_score": round(rerank_norm, 4),
                                    },
                                )
                            )
                        ranked_hits = sorted(
                            rescored, key=lambda h: h.rrf_score, reverse=True
                        )
                except Exception as exc:
                    from loguru import logger

                    observe_rag_rerank("error")
                    logger.debug("Cross-Encoder rerank skipped, keeping RRF order: {}", exc)

        selected: list[PersonalRagHit] = []
        used_chars = 0
        for hit in ranked_hits[:top_k]:
            hit_len = len(hit.content)
            if not selected:
                if hit_len > max_total_chars:
                    hit = PersonalRagHit(
                        chunk_id=hit.chunk_id,
                        parent_id=hit.parent_id,
                        source_type=hit.source_type,
                        doc_id=hit.doc_id,
                        doc_name=hit.doc_name,
                        section_path=hit.section_path,
                        chunk_type=hit.chunk_type,
                        content=hit.content[:max_total_chars].rstrip() + "...",
                        matched_child=hit.matched_child,
                        rrf_score=hit.rrf_score,
                        vec_score=hit.vec_score,
                        bm25_score=hit.bm25_score,
                        metadata=hit.metadata,
                    )
                selected.append(hit)
                used_chars += len(hit.content)
            elif used_chars + hit_len <= max_total_chars:
                selected.append(hit)
                used_chars += hit_len
            else:
                break

        confidence = _assess_confidence(selected, query=lex_q or q)
        return PersonalRagResult(
            hits=selected,
            confidence=confidence,
            top_vec_score=selected[0].vec_score if selected else 0.0,
            top_rrf_score=selected[0].rrf_score if selected else 0.0,
        )
