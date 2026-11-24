"""大模型供应商侧静态前缀缓存状态存储仓储。

仅保存模型服务端静态前缀缓存游标 ID（如火山引擎 Responses ``previous_response_id``），
刻意与业务对话历史表（``agent_sessions`` / ``agent_messages``）解耦存储；
由于主对话每轮需注入新鲜动态 WARM 上下文（时间/定位/护肤柜/长期记忆），多轮跨请求统一基于静态前缀缓存重建增量上下文。
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from Mojing.storage.database import Database


@dataclass(slots=True)
class PrefixCacheRecord:
    """单个活跃中的模型 Responses 静态前缀缓存(Prefix Cache)条目。"""

    id: int
    response_id: str
    expire_at: int | None
    metadata: dict[str, Any]


class LLMCacheRepository:
    """读写静态前缀缓存（``agent.agent_llm_prefix_caches``）的模型供应商缓存 ID。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def get_prefix_cache(
        self,
        *,
        provider: str,
        lane: str,
        tenant_key: str,
        session_key: str,
        model: str,
        thinking_type: str,
        prompt_fingerprint: str,
        tools_fingerprint: str,
        now_ts: int | None = None,
    ) -> PrefixCacheRecord | None:
        """查询仍在有效期内的模型供应商静态前缀缓存记录，已过期或不存在则返回 ``None``。"""
        now_ts = int(now_ts if now_ts is not None else time.time())
        cache_key = _prefix_cache_key(
            provider=provider,
            lane=lane,
            tenant_key=tenant_key,
            session_key=session_key,
            model=model,
            thinking_type=thinking_type,
            prompt_fingerprint=prompt_fingerprint,
            tools_fingerprint=tools_fingerprint,
        )
        async with self._db.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT cache_id, payload_json
                FROM agent.agent_llm_prefix_caches
                WHERE cache_key = $1
                  AND deleted = false
                  AND (expires_at IS NULL OR expires_at > $2)
                LIMIT 1
                """,
                cache_key,
                _ts_datetime(now_ts),
            )
            if row is not None:
                await conn.execute(
                    """
                    UPDATE agent.agent_llm_prefix_caches
                    SET updated_at = now()
                    WHERE cache_id = $1
                    """,
                    row["cache_id"],
                )
        if row is None:
            return None
        payload = _decode_metadata(row["payload_json"])
        return PrefixCacheRecord(
            id=0,
            response_id=str(payload.get("response_id") or ""),
            expire_at=int(payload["expire_at"])
            if payload.get("expire_at") is not None
            else None,
            metadata=dict(payload.get("metadata") or {}),
        )

    async def upsert_prefix_cache(
        self,
        *,
        provider: str,
        lane: str,
        tenant_key: str,
        session_key: str,
        model: str,
        thinking_type: str,
        prompt_fingerprint: str,
        tools_fingerprint: str,
        response_id: str,
        expire_at: int | None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """创建或刷新一条模型供应商静态前缀缓存记录。"""
        cache_key = _prefix_cache_key(
            provider=provider,
            lane=lane,
            tenant_key=tenant_key,
            session_key=session_key,
            model=model,
            thinking_type=thinking_type,
            prompt_fingerprint=prompt_fingerprint,
            tools_fingerprint=tools_fingerprint,
        )
        payload = {
            "provider": provider,
            "lane": lane,
            "tenant_key": tenant_key,
            "session_key": session_key,
            "model": model,
            "thinking_type": thinking_type,
            "prompt_fingerprint": prompt_fingerprint,
            "tools_fingerprint": tools_fingerprint,
            "response_id": response_id,
            "expire_at": expire_at,
            "metadata": metadata or {},
        }
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO agent.agent_llm_prefix_caches
                    (cache_id, cache_key, model, provider, payload_json,
                     expires_at, created_at, updated_at, deleted)
                VALUES
                    ($1, $2, $3, $4, $5::jsonb,
                     $6, now(), now(), false)
                ON CONFLICT (cache_id) DO UPDATE SET
                    cache_key = EXCLUDED.cache_key,
                    model = EXCLUDED.model,
                    provider = EXCLUDED.provider,
                    payload_json = EXCLUDED.payload_json,
                    expires_at = EXCLUDED.expires_at,
                    updated_at = now(),
                    deleted = false
                """,
                cache_key,
                cache_key,
                model,
                provider,
                json.dumps(payload, ensure_ascii=False, default=str),
                _ts_datetime(expire_at),
            )


def _decode_metadata(metadata_raw: Any) -> dict[str, Any]:
    if not metadata_raw:
        return {}
    try:
        if isinstance(metadata_raw, (bytes, bytearray)):
            metadata_raw = metadata_raw.decode("utf-8", errors="replace")
        metadata = (
            json.loads(metadata_raw) if isinstance(metadata_raw, str) else metadata_raw
        )
    except Exception:
        metadata = {}
    return metadata if isinstance(metadata, dict) else {}


def _prefix_cache_key(
    *,
    provider: str,
    lane: str,
    tenant_key: str,
    session_key: str,
    model: str,
    thinking_type: str,
    prompt_fingerprint: str,
    tools_fingerprint: str,
) -> str:
    raw = ":".join(
        [
            provider,
            lane,
            tenant_key,
            session_key,
            model,
            thinking_type,
            prompt_fingerprint,
            tools_fingerprint,
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _ts_datetime(ts: int | None) -> datetime | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(int(ts), UTC)
