"""基于 PostgreSQL + pgvector HNSW 的用户长期记忆持久化仓储。

特性：
- 写入端计算 384 维 MiniLM 句向量并直存 `embedding vector(384)`（配备 HNSW 余弦索引）；
- 彻底剔除 `embedding_json` 与 Python 内存全表扫描，粗排由 PG `ORDER BY embedding <=> $vec LIMIT K` 完成；
- 精排融合 pgvector 余弦相似度 + 2/3-gram BM25 + RRF + Ebbinghaus 衰减 + importance；
- 双时态状态机（active / outdated / conflicted / archived）保留完整版本演化链与 superseded_by。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from loguru import logger

from Mojing.agent.semantic_router import aencode_semantic_text
from Mojing.infra.json_utils import parse_json_dict as parse_json
from Mojing.memory.base import Memory, MemoryItem
from Mojing.memory.exact_records import format_pinned_records, is_exact_record_topic
from Mojing.product_resolver.bm25 import BM25
from Mojing.storage.postgres_database import PostgresDatabase

MEMORY_STATE_ACTIVE = "active"
MEMORY_STATE_OUTDATED = "outdated"
MEMORY_STATE_CONFLICTED = "conflicted"
MEMORY_STATE_ARCHIVED = "archived"
VALID_MEMORY_STATES: frozenset[str] = frozenset(
    {
        MEMORY_STATE_ACTIVE,
        MEMORY_STATE_OUTDATED,
        MEMORY_STATE_CONFLICTED,
        MEMORY_STATE_ARCHIVED,
    }
)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _safe_dt(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return _as_utc(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            return _as_utc(datetime.fromisoformat(raw.strip()))
        except ValueError:
            return None
    return None


def _seen_at(item: MemoryItem) -> datetime | None:
    meta = item.metadata or {}
    return _safe_dt(
        meta.get("seen_at") or meta.get("last_accessed_at") or meta.get("valid_from")
    )


def _rec_get(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key] if key in row else default
    except (KeyError, TypeError):
        return default


def _clamp_importance(value: Any, default: int = 3) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(1, min(5, parsed))


def compute_ebbinghaus_retention(
    age_days: float,
    access_count: int = 0,
    importance: int = 3,
    *,
    half_life_days: float = 30.0,
) -> float:
    """计算融合复习次数(access_count)与重要度(importance 1..5)的 Ebbinghaus 记忆保持率。"""
    age = max(0.0, float(age_days))
    acc = max(0, int(access_count))
    imp = _clamp_importance(importance)
    base_hl = max(1.0, float(half_life_days))
    effective_hl = base_hl * (1.0 + 0.35 * math.log1p(acc))
    decay = 0.5 ** (age / effective_hl)
    imp_norm = (imp - 1) / 4.0
    return max(0.0, min(1.0, 0.75 * decay + 0.25 * imp_norm))


def _format_pgvector(vec: Any) -> str | None:
    """将 384 维浮点序列格式化为 pgvector `'[v1,v2,...]'` 文本字面量。"""
    if vec is None:
        return None
    try:
        vals = list(vec)
    except TypeError:
        return None
    if not vals:
        return None
    return "[" + ",".join(f"{float(x):.6f}" for x in vals) + "]"


async def _aencode_pgvector(text: str) -> str | None:
    """异步编码 384 维 MiniLM 句向量并格式化为 pgvector 字符串。"""
    vec = await aencode_semantic_text(text)
    return _format_pgvector(vec)


def rank_memory_items(
    query: str,
    items: list[MemoryItem],
    *,
    top_k: int = 20,
    min_relevance: float = 0.0,
    now: datetime | None = None,
) -> list[MemoryItem]:
    """按 Hybrid v3 对 PG HNSW 粗排召回的活跃记忆精排：

    - 始终剔除非 `active` 状态条目（`outdated` / `conflicted` / `archived` 绝不污染工作记忆）；
    - 复用 PG `pgvector` HNSW 计算的 `vec_score`（无向量时自动退化 BM25 词法），
      结合 2/3-gram BM25 + RRF + Ebbinghaus 记忆保持率精排；
    - 严格保持输入排列无关性（Permutation Invariant）。
    """
    active_items = [
        it
        for it in items
        if str((it.metadata or {}).get("state", MEMORY_STATE_ACTIVE)).strip().lower()
        == MEMORY_STATE_ACTIVE
    ]
    if not active_items or top_k <= 0:
        return []

    ref_now = _as_utc(now) if now is not None else datetime.now(UTC)
    q = (query or "").strip()

    if not q:
        scored_empty: list[tuple[float, float, str, int]] = []
        for idx, it in enumerate(active_items):
            meta = it.metadata or {}
            seen = _seen_at(it)
            age = max(0.0, (ref_now - seen).total_seconds() / 86400.0) if seen else 30.0
            ret = compute_ebbinghaus_retention(
                age,
                int(meta.get("access_count", 0) or 0),
                int(meta.get("importance", 3) or 3),
            )
            scored_empty.append((ret, seen.timestamp() if seen else 0.0, it.key, idx))
        scored_empty.sort(reverse=True)
        return [active_items[idx] for _, _, _, idx in scored_empty[:top_k]]

    docs = [f"{it.key} {it.description or ''} {it.content or ''}" for it in active_items]
    bm25_scores = BM25(docs, ns=(2, 3)).scores(q)
    raw_sem: list[float | None] = []
    for it in active_items:
        vs = (it.metadata or {}).get("vec_score")
        if vs is None:
            raw_sem.append(None)
        else:
            raw_sem.append(max(0.0, min(1.0, float(vs))))
    has_sem = any(s is not None for s in raw_sem)

    lex_positives = sorted(
        [
            (bm25_scores[i], active_items[i].key, i)
            for i in range(len(active_items))
            if bm25_scores[i] >= 2.0
        ],
        reverse=True,
    )
    lex_ranks = {idx: rank for rank, (_, _, idx) in enumerate(lex_positives)}

    sem_positives = sorted(
        [
            (raw_sem[i] or 0.0, active_items[i].key, i)
            for i in range(len(active_items))
            if raw_sem[i] is not None and (raw_sem[i] or 0.0) >= 0.42
        ],
        reverse=True,
    )
    sem_ranks = {idx: rank for rank, (_, _, idx) in enumerate(sem_positives)}

    rrf_k = 30.0
    max_rrf = (2.0 / rrf_k) if has_sem else (1.0 / rrf_k)
    max_lex = max(bm25_scores, default=0.0)
    lex_denom = max(max_lex, 8.0)

    scored_v3: list[tuple[float, float, float, str, int]] = []
    for idx, it in enumerate(active_items):
        meta = it.metadata or {}
        raw_lex = bm25_scores[idx]
        lex_norm = (raw_lex / lex_denom) if raw_lex > 0.0 else 0.0
        raw_cos = raw_sem[idx] if (has_sem and raw_sem[idx] is not None) else 0.0
        sem_val = max(0.0, (raw_cos - 0.25) / 0.75) if has_sem else 0.0

        rrf_lex = (1.0 / (rrf_k + lex_ranks[idx])) if idx in lex_ranks else 0.0
        rrf_sem = (1.0 / (rrf_k + sem_ranks[idx])) if idx in sem_ranks else 0.0
        rrf_norm = (rrf_lex + rrf_sem) / max_rrf

        relevance = (
            (0.45 * sem_val + 0.45 * lex_norm + 0.10 * rrf_norm)
            if has_sem
            else lex_norm
        )
        if min_relevance > 0.0 and relevance < min_relevance:
            continue

        seen = _seen_at(it)
        age_days = max(0.0, (ref_now - seen).total_seconds() / 86400.0) if seen else 0.0
        retention = compute_ebbinghaus_retention(
            age_days,
            int(meta.get("access_count", 0) or 0),
            int(meta.get("importance", 3) or 3),
        )
        final_score = 0.78 * relevance + 0.22 * retention
        scored_v3.append(
            (final_score, relevance, seen.timestamp() if seen else 0.0, it.key, idx)
        )

    scored_v3.sort(reverse=True)
    return [active_items[idx] for _, _, _, _, idx in scored_v3[:top_k]]


class AgentMemory(Memory):
    """按租户严格隔离的 PostgreSQL + pgvector HNSW 长期记忆读写实现。"""

    def __init__(
        self, db: PostgresDatabase, tenant_key: str, source: str = "main"
    ) -> None:
        self._db = db
        self._tenant_key = tenant_key
        self._source = source
        self._pending_touch_tasks: set[asyncio.Task[Any]] = set()
        self._pending_touch_keys: set[str] = set()
        self._touch_flush_task: asyncio.Task[Any] | None = None
        self._touch_semaphore: asyncio.Semaphore | None = None
        self._touch_loop: asyncio.AbstractEventLoop | None = None

    async def get_active(self, key: str) -> MemoryItem | None:
        """按 topic 精确读取当前 active 条目（供 MemoryKeeper 幂等去重与冲突判定）。"""
        clean_key = str(key or "").strip()
        if not clean_key:
            return None
        memory_id = _memory_id(self._tenant_key, self._source, clean_key)
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT topic, description, content, memory_type, state,
                       valid_from, importance, access_count, last_accessed_at,
                       metadata_json
                FROM agent.agent_memory_entries
                WHERE memory_id = $1 AND deleted = false AND state = 'active'
                LIMIT 1
                """,
                memory_id,
            )
        if not rows:
            return None
        r = rows[0]
        meta = parse_json(_rec_get(r, "metadata_json"))
        meta["memory_type"] = _rec_get(r, "memory_type", "general")
        meta["state"] = _rec_get(r, "state", MEMORY_STATE_ACTIVE)
        meta["importance"] = _clamp_importance(_rec_get(r, "importance", 3))
        return MemoryItem(
            key=_rec_get(r, "topic", clean_key),
            content=_rec_get(r, "content", ""),
            description=_rec_get(r, "description", "") or "",
            metadata=meta,
        )

    async def supersede(self, old_key: str, *, new_key: str) -> bool:
        """将活跃旧主题条目标记为 outdated，并记录 valid_to 与 superseded_by。"""
        clean_old = str(old_key or "").strip()
        clean_new = str(new_key or "").strip()
        if not clean_old or not clean_new or clean_old == clean_new:
            return False
        old_id = _memory_id(self._tenant_key, self._source, clean_old)
        new_id = _memory_id(self._tenant_key, self._source, clean_new)
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT content, description, memory_type, state, valid_from,
                       importance, metadata_json, embedding::text AS embedding_text, created_at
                FROM agent.agent_memory_entries
                WHERE memory_id = $1 AND deleted = false AND state = 'active'
                LIMIT 1
                """,
                old_id,
            )
            if not rows:
                return False
            await conn.execute(
                """
                UPDATE agent.agent_memory_entries
                SET state = 'outdated',
                    valid_to = now(),
                    superseded_by = $2,
                    updated_at = now()
                WHERE memory_id = $1 AND deleted = false AND state = 'active'
                """,
                old_id,
                new_id,
            )
        return True

    async def store(
        self,
        key: str,
        content: str,
        *,
        description: str = "",
        metadata: dict | None = None,
        memory_type: str = "chitchat",
        importance: int = 3,
    ) -> None:
        if (
            is_exact_record_topic(key)
            and (metadata or {}).get("writer") != "exact_record"
        ):
            return
        if (
            str(memory_type or "") == "record"
            and (metadata or {}).get("writer") != "exact_record"
        ):
            return
        memory_id = _memory_id(self._tenant_key, self._source, key)
        token_count = len(content.split())
        memory_type = str(memory_type or "chitchat").strip() or "chitchat"
        meta = dict(metadata or {})
        eff_importance = _clamp_importance(meta.get("importance", importance))
        emb_vec = await _aencode_pgvector(f"{key} {description} {content}".strip())

        async with self._db.acquire() as conn:
            existing_rows = await conn.fetch(
                """
                SELECT content, description, memory_type, state, valid_from,
                       importance, metadata_json, embedding::text AS embedding_text, created_at
                FROM agent.agent_memory_entries
                WHERE memory_id = $1 AND deleted = false
                LIMIT 1
                """,
                memory_id,
            )
            existing = existing_rows[0] if existing_rows else None
            existing_content = (
                _rec_get(existing, "content", "") if existing is not None else ""
            )
            existing_state = (
                _rec_get(existing, "state", MEMORY_STATE_ACTIVE)
                if existing is not None
                else None
            )
            keep_valid_from = (
                existing is not None
                and existing_state == MEMORY_STATE_ACTIVE
                and existing_content == content
            )

            if (
                existing is not None
                and existing_state == MEMORY_STATE_ACTIVE
                and existing_content != content
            ):
                await self._insert_outdated_snapshot(conn, memory_id, key, existing)

            meta.pop("conflict_candidate", None)
            meta.pop("conflict_reason", None)
            new_valid_from = _rec_get(existing, "valid_from") if keep_valid_from else None
            await conn.execute(
                """
                INSERT INTO agent.agent_memory_entries
                    (memory_id, user_id, tenant_key, source, memory_type,
                     topic, description, content, token_count, metadata_json,
                     state, valid_from, valid_to, superseded_by, importance, embedding,
                     created_at, updated_at, deleted)
                VALUES
                    ($1, $2, $2, $3, $4,
                     $5, $6, $7, $8, $9::jsonb,
                     'active', now(), NULL, NULL, $10, $11::vector,
                     now(), now(), false)
                ON CONFLICT (memory_id) DO UPDATE SET
                    description = EXCLUDED.description,
                    content = EXCLUDED.content,
                    memory_type = EXCLUDED.memory_type,
                    token_count = EXCLUDED.token_count,
                    metadata_json = EXCLUDED.metadata_json,
                    state = 'active',
                    valid_from = COALESCE($12, now()),
                    valid_to = NULL,
                    superseded_by = NULL,
                    importance = EXCLUDED.importance,
                    embedding = COALESCE(EXCLUDED.embedding, agent.agent_memory_entries.embedding),
                    updated_at = now(),
                    deleted = false
                """,
                memory_id,
                self._tenant_key,
                self._source,
                memory_type,
                key,
                description,
                content,
                token_count,
                json.dumps(meta, ensure_ascii=False, default=str),
                eff_importance,
                emb_vec,
                new_valid_from,
            )

    async def _insert_outdated_snapshot(
        self, conn: Any, memory_id: str, key: str, existing: Any
    ) -> None:
        """将旧版活跃记忆复制为不可变 outdated 快照并记录 valid_to / superseded_by。"""
        hist_id = f"{memory_id}:hist:{uuid.uuid4().hex[:12]}"
        old_valid_from = _rec_get(existing, "valid_from") or _rec_get(
            existing, "created_at"
        )
        old_desc = _rec_get(existing, "description", "") or ""
        old_type = _rec_get(existing, "memory_type", "chitchat") or "chitchat"
        old_content = _rec_get(existing, "content", "")
        old_imp = _clamp_importance(_rec_get(existing, "importance", 3))
        old_meta = _rec_get(existing, "metadata_json", {})
        old_meta_json = (
            old_meta
            if isinstance(old_meta, str)
            else json.dumps(old_meta or {}, ensure_ascii=False, default=str)
        )
        old_emb_text = _rec_get(existing, "embedding_text")
        await conn.execute(
            """
            INSERT INTO agent.agent_memory_entries
                (memory_id, user_id, tenant_key, source, memory_type,
                 topic, description, content, token_count, metadata_json,
                 state, valid_from, valid_to, superseded_by, importance, embedding,
                 created_at, updated_at, deleted)
            VALUES
                ($1, $2, $2, $3, $4,
                 $5, $6, $7, $8, $9::jsonb,
                 $10, COALESCE($11, now()), now(), $12, $13, $14::vector,
                 COALESCE($11, now()), now(), false)
            """,
            hist_id,
            self._tenant_key,
            self._source,
            old_type,
            key,
            old_desc,
            old_content,
            len(str(old_content).split()),
            old_meta_json,
            MEMORY_STATE_OUTDATED,
            old_valid_from,
            memory_id,
            old_imp,
            old_emb_text,
        )

    async def mark_conflicted(
        self, key: str, candidate_content: str, *, reason: str = ""
    ) -> bool:
        memory_id = _memory_id(self._tenant_key, self._source, key)
        patch = {
            "conflict_candidate": candidate_content,
            "conflict_reason": reason,
        }
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT metadata_json FROM agent.agent_memory_entries
                WHERE memory_id = $1 AND deleted = false AND state = 'active'
                LIMIT 1
                """,
                memory_id,
            )
            if not rows:
                return False
            old_meta = parse_json(_rec_get(rows[0], "metadata_json"))
            old_meta.update(patch)
            await conn.execute(
                """
                UPDATE agent.agent_memory_entries
                SET state = 'conflicted',
                    metadata_json = $2::jsonb,
                    updated_at = now()
                WHERE memory_id = $1 AND deleted = false
                """,
                memory_id,
                json.dumps(old_meta, ensure_ascii=False, default=str),
            )
        return True

    async def resolve_conflict(
        self,
        key: str,
        chosen_content: str,
        *,
        description: str | None = None,
        importance: int | None = None,
    ) -> None:
        memory_id = _memory_id(self._tenant_key, self._source, key)
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT content, description, memory_type, state, valid_from,
                       importance, metadata_json, embedding::text AS embedding_text, created_at
                FROM agent.agent_memory_entries
                WHERE memory_id = $1 AND deleted = false
                LIMIT 1
                """,
                memory_id,
            )
            existing = rows[0] if rows else None
            eff_desc = (
                description
                if description is not None
                else (_rec_get(existing, "description", "") or "")
            )
            eff_imp = _clamp_importance(
                importance
                if importance is not None
                else _rec_get(existing, "importance", 3)
            )
            meta = parse_json(_rec_get(existing, "metadata_json"))
            meta.pop("conflict_candidate", None)
            meta.pop("conflict_reason", None)
            if existing is not None and _rec_get(existing, "content", "") != chosen_content:
                await self._insert_outdated_snapshot(conn, memory_id, key, existing)
            emb_vec = await _aencode_pgvector(f"{key} {eff_desc} {chosen_content}".strip())
            await conn.execute(
                """
                UPDATE agent.agent_memory_entries
                SET content = $2,
                    description = $3,
                    token_count = $4,
                    metadata_json = $5::jsonb,
                    state = 'active',
                    valid_from = now(),
                    valid_to = NULL,
                    superseded_by = NULL,
                    importance = $6,
                    embedding = COALESCE($7::vector, embedding),
                    updated_at = now()
                WHERE memory_id = $1 AND deleted = false
                """,
                memory_id,
                chosen_content,
                eff_desc,
                len(chosen_content.split()),
                json.dumps(meta, ensure_ascii=False, default=str),
                eff_imp,
                emb_vec,
            )

    async def get_history(self, key: str) -> list[dict[str, Any]]:
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT memory_id, topic, description, content, memory_type,
                       state, valid_from, valid_to, superseded_by,
                       access_count, last_accessed_at, importance, created_at, updated_at
                FROM agent.agent_memory_entries
                WHERE user_id = $1
                  AND source = $2
                  AND topic = $3
                  AND deleted = false
                ORDER BY COALESCE(valid_from, created_at) DESC, created_at DESC
                """,
                self._tenant_key,
                self._source,
                key,
            )
        return [
            {
                "memory_id": _rec_get(r, "memory_id"),
                "topic": _rec_get(r, "topic"),
                "description": _rec_get(r, "description") or "",
                "content": _rec_get(r, "content") or "",
                "memory_type": _rec_get(r, "memory_type"),
                "state": _rec_get(r, "state", MEMORY_STATE_ACTIVE),
                "valid_from": _rec_get(r, "valid_from"),
                "valid_to": _rec_get(r, "valid_to"),
                "superseded_by": _rec_get(r, "superseded_by"),
                "access_count": int(_rec_get(r, "access_count", 0) or 0),
                "importance": _clamp_importance(_rec_get(r, "importance", 3)),
            }
            for r in rows
        ]

    async def archive_cold_memories(self, *, max_active: int = 100) -> int:
        limit = max(1, int(max_active))
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT memory_id, topic, access_count, importance,
                       COALESCE(last_accessed_at, last_referenced_at, updated_at, created_at) AS seen_at
                FROM agent.agent_memory_entries
                WHERE user_id = $1
                  AND source = $2
                  AND deleted = false
                  AND state = 'active'
                  AND memory_type <> 'record'
                """,
                self._tenant_key,
                self._source,
            )
            if len(rows) <= limit:
                return 0
            now_dt = datetime.now(UTC)
            ranked: list[tuple[float, float, str, str]] = []
            for r in rows:
                mid = str(_rec_get(r, "memory_id"))
                topic = str(_rec_get(r, "topic", ""))
                seen = _safe_dt(_rec_get(r, "seen_at"))
                age = max(0.0, (now_dt - seen).total_seconds() / 86400.0) if seen else 90.0
                ret = compute_ebbinghaus_retention(
                    age,
                    int(_rec_get(r, "access_count", 0) or 0),
                    int(_rec_get(r, "importance", 3) or 3),
                )
                ranked.append((ret, seen.timestamp() if seen else 0.0, topic, mid))
            ranked.sort()
            victim_ids = [mid for _, _, _, mid in ranked[: len(rows) - limit]]
            await conn.execute(
                """
                UPDATE agent.agent_memory_entries
                SET state = 'archived',
                    updated_at = now()
                WHERE memory_id = ANY($1::text[])
                  AND deleted = false
                """,
                victim_ids,
            )
            return len(victim_ids)

    async def list_exact_records(self) -> list[MemoryItem]:
        async with self._db.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT topic, description, content, metadata_json
                FROM agent.agent_memory_entries
                WHERE user_id = $1
                  AND source = $2
                  AND memory_type = 'record'
                  AND deleted = false
                ORDER BY updated_at DESC
                """,
                self._tenant_key,
                self._source,
            )
        return [
            MemoryItem(
                key=row["topic"],
                content=row["content"],
                description=row["description"] or "",
                metadata=parse_json(row["metadata_json"])
                if "metadata_json" in row
                else {},
            )
            for row in rows
        ]

    async def as_section(self, query: str = "", top_k: int = 20) -> str:
        records, items = await asyncio.gather(
            self.list_exact_records(),
            self.retrieve(query=query, top_k=top_k, include_records=False),
        )
        parts: list[str] = []
        pinned = format_pinned_records(records)
        if pinned:
            parts.append(pinned)
        if items:
            lines = [
                f"- {item.key} — {item.description or item.content[:80]}"
                for item in items
            ]
            parts.append("# Memory\n\n" + "\n".join(lines))
        return "\n\n".join(parts)

    async def retrieve(
        self,
        query: str = "",
        top_k: int = 20,
        include_records: bool = True,
        *,
        query_embedding: Any | None = None,
        min_relevance: float = 0.0,
    ) -> list[MemoryItem]:
        """PG pgvector HNSW 粗排 + BM25/Ebbinghaus/importance 混合精排。"""
        records = await self.list_exact_records() if include_records else []
        record_keys = {item.key for item in records}
        q = str(query or "").strip()
        coarse_k = max(int(top_k) * 8, 80)
        salience_k = min(max(int(top_k) * 2, 16), 32)

        vec_literal: str | None = None
        if q:
            q_vec = (
                query_embedding
                if query_embedding is not None
                else await aencode_semantic_text(q)
            )
            vec_literal = _format_pgvector(q_vec)

        async with self._db.acquire() as conn:
            if q and vec_literal:
                rows = await conn.fetch(
                    """
                    SELECT topic, description, content,
                           state, valid_from, access_count, last_accessed_at,
                           importance,
                           GREATEST(0.0, LEAST(1.0, 1.0 - (embedding <=> $3::vector))) AS vec_score,
                           COALESCE(last_accessed_at, last_referenced_at, updated_at, created_at) AS seen_at
                    FROM agent.agent_memory_entries
                    WHERE user_id = $1
                      AND source = $2
                      AND deleted = false
                      AND state = 'active'
                      AND memory_type <> 'record'
                      AND embedding IS NOT NULL
                    ORDER BY embedding <=> $3::vector ASC
                    LIMIT $4
                    """,
                    self._tenant_key,
                    self._source,
                    vec_literal,
                    coarse_k,
                )
                salience_rows = await conn.fetch(
                    """
                    SELECT topic, description, content,
                           state, valid_from, access_count, last_accessed_at,
                           importance,
                           CASE
                               WHEN embedding IS NOT NULL
                               THEN GREATEST(0.0, LEAST(1.0, 1.0 - (embedding <=> $3::vector)))
                               ELSE NULL::double precision
                           END AS vec_score,
                           COALESCE(last_accessed_at, last_referenced_at, updated_at, created_at) AS seen_at
                    FROM agent.agent_memory_entries
                    WHERE user_id = $1
                      AND source = $2
                      AND deleted = false
                      AND state = 'active'
                      AND memory_type <> 'record'
                    ORDER BY importance DESC, access_count DESC, updated_at DESC
                    LIMIT $4
                    """,
                    self._tenant_key,
                    self._source,
                    vec_literal,
                    salience_k,
                )
                if salience_rows:
                    seen_topics = {_rec_get(r, "topic") for r in rows}
                    rows = list(rows)
                    for sr in salience_rows:
                        t = _rec_get(sr, "topic")
                        if t not in seen_topics:
                            seen_topics.add(t)
                            rows.append(sr)
            else:
                limit_n = coarse_k if q else int(top_k)
                rows = await conn.fetch(
                    """
                    SELECT topic, description, content,
                           state, valid_from, access_count, last_accessed_at,
                           importance, NULL::double precision AS vec_score,
                           COALESCE(last_accessed_at, last_referenced_at, updated_at, created_at) AS seen_at
                    FROM agent.agent_memory_entries
                    WHERE user_id = $1
                      AND source = $2
                      AND deleted = false
                      AND state = 'active'
                      AND memory_type <> 'record'
                    ORDER BY
                        (memory_type = 'skin') DESC,
                        COALESCE(last_accessed_at, last_referenced_at, created_at) DESC,
                        created_at DESC
                    LIMIT $3
                    """,
                    self._tenant_key,
                    self._source,
                    limit_n,
                )
        if not rows:
            if records:
                self._schedule_touch([item.key for item in records])
            return records
        items = [
            MemoryItem(
                key=_rec_get(row, "topic"),
                content=_rec_get(row, "content", ""),
                description=_rec_get(row, "description", "") or "",
                metadata={
                    k: v
                    for k, v in {
                        "seen_at": _rec_get(row, "seen_at"),
                        "state": _rec_get(row, "state", MEMORY_STATE_ACTIVE),
                        "valid_from": _rec_get(row, "valid_from"),
                        "access_count": int(_rec_get(row, "access_count", 0) or 0),
                        "last_accessed_at": _rec_get(row, "last_accessed_at"),
                        "importance": _clamp_importance(_rec_get(row, "importance", 3)),
                        "vec_score": _rec_get(row, "vec_score"),
                    }.items()
                    if v is not None
                },
            )
            for row in rows
        ]
        if q:
            items = rank_memory_items(
                q,
                items,
                top_k=int(top_k),
                min_relevance=min_relevance,
            )
        items = [item for item in items if item.key not in record_keys]
        merged = [*records, *items]
        self._schedule_touch([item.key for item in merged])
        return merged

    async def delete(self, key: str) -> None:
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                UPDATE agent.agent_memory_entries
                SET deleted = true, updated_at = now()
                WHERE user_id = $1
                  AND source = $2
                  AND topic = $3
                  AND deleted = false
                """,
                self._tenant_key,
                self._source,
                key,
            )

    def _get_touch_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._touch_semaphore is None or self._touch_loop is not loop:
            import os

            raw_limit = os.getenv("MOJING_MEMORY_TOUCH_MAX_CONCURRENCY", "16").strip()
            try:
                limit = max(1, int(raw_limit))
            except ValueError:
                limit = 16
            self._touch_semaphore = asyncio.Semaphore(limit)
            self._touch_loop = loop
        return self._touch_semaphore

    def _schedule_touch(self, keys: list[str]) -> None:
        if not keys:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._pending_touch_keys.update(k for k in keys if k)
        if self._touch_flush_task is not None and not self._touch_flush_task.done():
            return
        task = loop.create_task(self._flush_coalesced_touches())
        self._touch_flush_task = task
        self._pending_touch_tasks.add(task)
        task.add_done_callback(self._pending_touch_tasks.discard)

    async def flush_pending_touches(self) -> None:
        pending = [t for t in list(self._pending_touch_tasks) if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=False)

    async def _flush_coalesced_touches(self) -> None:
        sem = self._get_touch_semaphore()
        try:
            while self._pending_touch_keys:
                batch = sorted(self._pending_touch_keys)
                self._pending_touch_keys.clear()
                async with sem:
                    await self._touch_safe(batch)
        finally:
            if self._touch_flush_task is asyncio.current_task():
                self._touch_flush_task = None

    async def _touch_safe(self, keys: list[str]) -> None:
        try:
            await self._touch(keys)
        except Exception as exc:
            logger.warning(
                "AgentMemory async _touch failed ({}: {})", type(exc).__name__, exc
            )

    async def _touch(self, keys: list[str]) -> None:
        if not keys:
            return
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                UPDATE agent.agent_memory_entries
                SET access_count = COALESCE(access_count, 0) + 1,
                    last_accessed_at = now(),
                    last_referenced_at = now(),
                    updated_at = now()
                WHERE user_id = $1
                  AND source = $2
                  AND topic = ANY($3::text[])
                  AND deleted = false
                """,
                self._tenant_key,
                self._source,
                keys,
            )


def _memory_id(tenant_key: str, source: str, key: str) -> str:
    return hashlib.sha256(f"{tenant_key}:{source}:{key}".encode()).hexdigest()[:32]
