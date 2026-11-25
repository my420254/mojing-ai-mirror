"""大模型供应商侧静态前缀缓存状态存储仓储（Redis + 进程内兜底）。"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any

from loguru import logger

_PREFIX_CACHE_KEY_PREFIX = "mojing:llm_prefix:v1:"
_DEFAULT_TTL_S = 3600


@dataclass(slots=True)
class PrefixCacheRecord:
    """单个活跃中的模型 Responses 静态前缀缓存(Prefix Cache)条目。"""

    id: int
    response_id: str
    expire_at: int | None
    metadata: dict[str, Any]


class LLMCacheRepository:
    """读写 Redis 中的静态前缀缓存 ID（已从 PostgreSQL 迁出）。"""

    def __init__(self, db: Any = None, *, redis_client: Any | None = None) -> None:
        self._db = db
        self._redis = redis_client
        self._mem: dict[str, tuple[str, int | None]] = {}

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
        raw: str | bytes | None = None
        if self._redis is not None:
            try:
                raw = await self._redis.get(f"{_PREFIX_CACHE_KEY_PREFIX}{cache_key}")
            except Exception as exc:
                logger.debug("llm_cache redis get skipped: {}", exc)
                raw = None
        else:
            entry = self._mem.get(cache_key)
            if entry is not None:
                val, exp = entry
                if exp is None or exp > now_ts:
                    raw = val
                else:
                    self._mem.pop(cache_key, None)
        if not raw:
            return None
        payload = _decode_metadata(raw)
        expire_at = int(payload["expire_at"]) if payload.get("expire_at") is not None else None
        if expire_at is not None and expire_at <= now_ts:
            return None
        return PrefixCacheRecord(
            id=0,
            response_id=str(payload.get("response_id") or ""),
            expire_at=expire_at,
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
        expire_at: int | None = None,
        metadata: dict[str, Any] | None = None,
        now_ts: int | None = None,
    ) -> None:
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
        payload_str = json.dumps(
            {
                "response_id": str(response_id or ""),
                "expire_at": expire_at,
                "metadata": dict(metadata or {}),
            },
            ensure_ascii=False,
        )
        ttl_s = max(60, int(expire_at - now_ts)) if expire_at is not None else _DEFAULT_TTL_S
        if self._redis is not None:
            try:
                await self._redis.set(
                    f"{_PREFIX_CACHE_KEY_PREFIX}{cache_key}",
                    payload_str,
                    ex=ttl_s,
                )
            except Exception as exc:
                logger.debug("llm_cache redis set skipped: {}", exc)
        else:
            self._mem[cache_key] = (payload_str, expire_at)

    async def delete_session_caches(self, *, tenant_key: str, session_key: str) -> int:
        del tenant_key, session_key
        return 0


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
    raw = "|".join(
        [
            str(provider or ""),
            str(lane or ""),
            str(tenant_key or ""),
            str(session_key or ""),
            str(model or ""),
            str(thinking_type or ""),
            str(prompt_fingerprint or ""),
            str(tools_fingerprint or ""),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _decode_metadata(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="ignore")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {}
    return {}
