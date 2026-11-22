"""大模型供应商侧前缀缓存状态存储仓储。

这些表仅保存模型服务端运行时缓存游标 ID（如火山引擎 Responses ``previous_response_id``），
刻意与业务对话历史表（``agent_sessions`` / ``agent_messages``）彻底解耦存储。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from Mojing.storage.database import Database


@dataclass(slots=True)
class SessionCacheRecord:
    """单个活跃中的模型 Responses API 会话级缓存链窗口记录。"""

    id: int
    response_id: str
    base_response_id: str | None
    turn_count: int
    expire_at: int | None
    main_consolidated_from: int
    context_fingerprint: str | None
    metadata: dict[str, Any]


@dataclass(slots=True)
class PrefixCacheRecord:
    """单个活跃中的模型 Responses 静态前缀缓存（Prefix Cache）条目。"""

    id: int
    response_id: str
    expire_at: int | None
    metadata: dict[str, Any]


class LLMCacheRepository:
    """读写静态前缀缓存或无工具会话链路由的模型供应商缓存 ID。"""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._session_cache: dict[tuple[str, ...], SessionCacheRecord] = {}
        self._session_lock = asyncio.Lock()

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
        metadata_json = json.dumps(metadata or {}, ensure_ascii=False)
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

    async def get_session_cache(
        self,
        *,
        provider: str,
        lane: str,
        tenant_key: str,
        session_key: str,
        model: str,
        thinking_type: str,
        cache_mode: str,
        prompt_fingerprint: str,
        context_version: int,
        now_ts: int | None = None,
    ) -> SessionCacheRecord | None:
        """获取无工具快捷聊天链路当前活跃的会话前缀缓存行。"""
        now_ts = int(now_ts if now_ts is not None else time.time())
        cache_key = _session_cache_key(
            provider=provider,
            lane=lane,
            tenant_key=tenant_key,
            session_key=session_key,
            model=model,
            thinking_type=thinking_type,
            cache_mode=cache_mode,
            prompt_fingerprint=prompt_fingerprint,
            context_version=context_version,
        )
        async with self._session_lock:
            cached = self._session_cache.get(cache_key)
            if cached and (cached.expire_at is None or cached.expire_at > now_ts):
                return cached
            if cached is not None:
                self._session_cache.pop(cache_key, None)

        pg_cache_key = _pg_session_cache_id(cache_key)
        async with self._db.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT cache_id, payload_json
                FROM agent.agent_llm_session_caches
                WHERE cache_id = $1
                  AND deleted = false
                  AND (expires_at IS NULL OR expires_at > $2)
                LIMIT 1
                """,
                pg_cache_key,
                _ts_datetime(now_ts),
            )
            if row is not None:
                await conn.execute(
                    """
                    UPDATE agent.agent_llm_session_caches
                    SET updated_at = now()
                    WHERE cache_id = $1
                    """,
                    row["cache_id"],
                )
        if row is None:
            return None
        payload = _decode_metadata(row["payload_json"])
        record = SessionCacheRecord(
            id=0,
            response_id=str(payload.get("response_id") or ""),
            base_response_id=str(payload["base_response_id"])
            if payload.get("base_response_id")
            else None,
            turn_count=int(payload.get("turn_count") or 0),
            expire_at=int(payload["expire_at"])
            if payload.get("expire_at") is not None
            else None,
            main_consolidated_from=int(payload.get("main_consolidated_from") or 0),
            context_fingerprint=str(payload["context_fingerprint"])
            if payload.get("context_fingerprint")
            else None,
            metadata=dict(payload.get("metadata") or {}),
        )
        async with self._session_lock:
            self._session_cache[cache_key] = record
        return record

    async def upsert_session_cache(
        self,
        *,
        provider: str,
        lane: str,
        tenant_key: str,
        session_key: str,
        model: str,
        thinking_type: str,
        cache_mode: str,
        prompt_fingerprint: str,
        context_version: int,
        main_consolidated_from: int,
        context_fingerprint: str | None,
        response_id: str,
        base_response_id: str | None,
        turn_count: int,
        expire_at: int | None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """创建或更新无工具快捷聊天链路对应的活跃会话前缀缓存行。"""
        metadata_json = json.dumps(metadata or {}, ensure_ascii=False)
        cache_key = _session_cache_key(
            provider=provider,
            lane=lane,
            tenant_key=tenant_key,
            session_key=session_key,
            model=model,
            thinking_type=thinking_type,
            cache_mode=cache_mode,
            prompt_fingerprint=prompt_fingerprint,
            context_version=context_version,
        )
        pg_cache_id = _pg_session_cache_id(cache_key)
        payload = {
            "provider": provider,
            "lane": lane,
            "tenant_key": tenant_key,
            "session_key": session_key,
            "model": model,
            "thinking_type": thinking_type,
            "cache_mode": cache_mode,
            "prompt_fingerprint": prompt_fingerprint,
            "context_version": int(context_version or 0),
            "main_consolidated_from": int(main_consolidated_from or 0),
            "context_fingerprint": context_fingerprint,
            "response_id": response_id,
            "base_response_id": base_response_id,
            "turn_count": int(turn_count or 0),
            "expire_at": expire_at,
            "metadata": metadata or {},
        }
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO agent.agent_llm_session_caches
                    (cache_id, user_id, session_id, cache_key, model,
                     payload_json, expires_at, created_at, updated_at, deleted)
                VALUES
                    ($1, $2, $3, $4, $5,
                     $6::jsonb, $7, now(), now(), false)
                ON CONFLICT (cache_id) DO UPDATE SET
                    user_id = EXCLUDED.user_id,
                    session_id = EXCLUDED.session_id,
                    cache_key = EXCLUDED.cache_key,
                    model = EXCLUDED.model,
                    payload_json = EXCLUDED.payload_json,
                    expires_at = EXCLUDED.expires_at,
                    updated_at = now(),
                    deleted = false
                """,
                pg_cache_id,
                tenant_key,
                session_key,
                pg_cache_id,
                model,
                json.dumps(payload, ensure_ascii=False, default=str),
                _ts_datetime(expire_at),
            )
        async with self._session_lock:
            self._session_cache[cache_key] = SessionCacheRecord(
                id=0,
                response_id=response_id,
                base_response_id=base_response_id,
                turn_count=int(turn_count or 0),
                expire_at=expire_at,
                main_consolidated_from=int(main_consolidated_from or 0),
                context_fingerprint=context_fingerprint,
                metadata=dict(metadata or {}),
            )

    async def invalidate_session_cache(
        self,
        *,
        provider: str,
        lane: str,
        tenant_key: str,
        session_key: str,
        cache_mode: str,
    ) -> None:
        """将指定会话的供应商前缀缓存链路标记为失效，绝不影响或改动业务对话历史。"""
        async with self._db.acquire() as conn:
            await conn.execute(
                """
                UPDATE agent.agent_llm_session_caches
                SET deleted = true,
                    updated_at = now()
                WHERE user_id = $1
                  AND session_id = $2
                  AND payload_json->>'provider' = $3
                  AND payload_json->>'lane' = $4
                  AND payload_json->>'cache_mode' = $5
                  AND deleted = false
                """,
                tenant_key,
                session_key,
                provider,
                lane,
                cache_mode,
            )
        async with self._session_lock:
            stale_keys = [
                key
                for key in self._session_cache
                if key[0] == provider
                and key[1] == lane
                and key[2] == tenant_key
                and key[3] == session_key
                and key[6] == cache_mode
            ]
            for key in stale_keys:
                self._session_cache.pop(key, None)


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


def _session_cache_key(
    *,
    provider: str,
    lane: str,
    tenant_key: str,
    session_key: str,
    model: str,
    thinking_type: str,
    cache_mode: str,
    prompt_fingerprint: str,
    context_version: int,
) -> tuple[str, ...]:
    return (
        provider,
        lane,
        tenant_key,
        session_key,
        model,
        thinking_type,
        cache_mode,
        prompt_fingerprint,
        str(int(context_version or 0)),
    )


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


def _pg_session_cache_id(cache_key: tuple[str, ...]) -> str:
    return hashlib.sha256(":".join(cache_key).encode("utf-8")).hexdigest()[:32]


def _ts_datetime(ts: int | None) -> datetime | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(int(ts), UTC)
