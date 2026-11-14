"""Agent memory storage backed by PostgreSQL."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from Mojing.agent.memory.exact_records import format_pinned_records, is_exact_record_topic
from simpleclaw.memory.base import Memory, MemoryItem
from Mojing.product_resolver.bm25 import BM25
from Mojing.storage.postgres_database import PostgresDatabase


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _seen_at(item: MemoryItem) -> datetime | None:
    raw = (item.metadata or {}).get("seen_at")
    if isinstance(raw, datetime):
        return _as_utc(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            return _as_utc(datetime.fromisoformat(raw.strip()))
        except ValueError:
            return None
    return None


def _newest_first(items: list[MemoryItem]) -> list[MemoryItem]:
    return sorted(
        enumerate(items),
        key=lambda pair: (_seen_at(pair[1]) or datetime.min.replace(tzinfo=timezone.utc), -pair[0]),
        reverse=True,
    )


def rank_memory_items(
    query: str,
    items: list[MemoryItem],
    *,
    top_k: int = 20,
) -> list[MemoryItem]:
    """Rank this user's memory rows by the query. Recency only breaks ties.

    ``seen_at`` comes from the row timestamp. List position is not recency:
    an older matching row must still outrank a newer unrelated one.
    """
    q = (query or "").strip()
    if not q or len(items) <= 1:
        return items[:top_k]

    docs = [f"{it.key} {it.description or ''} {it.content or ''}" for it in items]
    scores = BM25(docs).scores(q)
    max_score = max(scores, default=0.0)
    if max_score <= 0.0:
        return [item for _, item in _newest_first(items)[:top_k]]

    stamped = [ts for ts in (_seen_at(item) for item in items) if ts is not None]
    newest = max(stamped) if stamped else None
    scored: list[tuple[float, float, int]] = []
    for idx, raw_score in enumerate(scores):
        lexical = raw_score / max_score
        seen = _seen_at(items[idx])
        if seen is None or newest is None:
            recency = 0.0
        else:
            age_days = max(0.0, (newest - seen).total_seconds() / 86400.0)
            recency = 1.0 / (1.0 + 0.15 * age_days)
        scored.append((0.88 * lexical + 0.12 * recency, seen.timestamp() if seen else 0.0, idx))

    scored.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
    return [items[idx] for _, _, idx in scored[:top_k]]


class AgentMemory(Memory):
    """PostgreSQL-backed tenant-scoped Memory implementation."""

    def __init__(self, db: PostgresDatabase, tenant_key: str, source: str = "main") -> None:
        self._db = db
        self._tenant_key = tenant_key
        self._source = source

    async def store(
        self,
        key: str,
        content: str,
        *,
        description: str = "",
        metadata: dict | None = None,
        memory_type: str = "chitchat",
    ) -> None:
        if is_exact_record_topic(key) and (metadata or {}).get("writer") != "exact_record":
            return
        if str(memory_type or "") == "record" and (metadata or {}).get("writer") != "exact_record":
            return
        memory_id = _memory_id(self._tenant_key, self._source, key)
        token_count = len(content.split())
        memory_type = str(memory_type or "chitchat").strip() or "chitchat"
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO agent.agent_memory_entries
                    (memory_id, user_id, tenant_key, source, memory_type,
                     topic, description, content, token_count, metadata_json,
                     created_at, updated_at, deleted)
                VALUES
                    ($1, $2, $2, $3, $4,
                     $5, $6, $7, $8, $9::jsonb,
                     now(), now(), false)
                ON CONFLICT (memory_id) DO UPDATE SET
                    description = EXCLUDED.description,
                    content = EXCLUDED.content,
                    memory_type = EXCLUDED.memory_type,
                    token_count = EXCLUDED.token_count,
                    metadata_json = EXCLUDED.metadata_json,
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
                json.dumps(metadata or {}, ensure_ascii=False, default=str),
            )

    async def list_exact_records(self) -> list[MemoryItem]:
        """原文记录不参与窗口裁剪，每次整表读出。"""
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
                metadata=parse_json(row["metadata_json"]) if "metadata_json" in row else {},
            )
            for row in rows
        ]

    async def as_section(self, query: str = "", top_k: int = 20) -> str:
        records = await self.list_exact_records()
        items = await self.retrieve(query=query, top_k=top_k, include_records=False)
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
    ) -> list[MemoryItem]:
        records = await self.list_exact_records() if include_records else []
        record_keys = {item.key for item in records}
        q = str(query or "").strip()
        async with self._db.acquire() as conn:
            if q:
                rows = await conn.fetch(
                    """
                    SELECT topic, description, content,
                           COALESCE(last_referenced_at, updated_at, created_at) AS seen_at
                    FROM agent.agent_memory_entries
                    WHERE user_id = $1
                      AND source = $2
                      AND deleted = false
                      AND memory_type <> 'record'
                    """,
                    self._tenant_key,
                    self._source,
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT topic, description, content
                    FROM agent.agent_memory_entries
                    WHERE user_id = $1
                      AND source = $2
                      AND deleted = false
                      AND memory_type <> 'record'
                    ORDER BY
                        (memory_type = 'skin') DESC,
                        COALESCE(last_referenced_at, created_at) DESC,
                        created_at DESC
                    LIMIT $3
                    """,
                    self._tenant_key,
                    self._source,
                    int(top_k),
                )
        if not rows:
            if records:
                await self._touch([item.key for item in records])
            return records
        items = [
            MemoryItem(
                key=row["topic"],
                content=row["content"],
                description=row["description"] or "",
                metadata={"seen_at": row["seen_at"]} if q and row["seen_at"] is not None else {},
            )
            for row in rows
        ]
        if q:
            items = rank_memory_items(q, items, top_k=int(top_k))
        items = [item for item in items if item.key not in record_keys]
        merged = [*records, *items]
        await self._touch([item.key for item in merged])
        return merged

    async def delete(self, key: str) -> None:
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                UPDATE agent.agent_memory_entries
                SET deleted = true,
                    updated_at = now()
                WHERE user_id = $1
                  AND source = $2
                  AND topic = $3
                  AND deleted = false
                """,
                self._tenant_key,
                self._source,
                key,
            )

    async def _touch(self, keys: list[str]) -> None:
        if not keys:
            return
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                UPDATE agent.agent_memory_entries
                SET last_referenced_at = now(),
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
    return hashlib.sha256(f"{tenant_key}:{source}:{key}".encode("utf-8")).hexdigest()[:32]


def parse_json(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}
