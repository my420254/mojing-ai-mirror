"""Redis Read-Through Cache Replica with Stampede, Penetration, and Avalanche Protection.

================================================================================
Architectural Principles (Strict Ledger vs. Ephemeral Replica Boundary):
1. PostgreSQL is the sole authoritative ledger for:
   - Session messages & conversation transcripts (`agent.agent_messages`)
   - User skincare cabinet items (`cabinet`)
   - Volcengine Ark prefix cache IDs (`llm_cache_repo`)
   - External Kafka task outbox (`runtime_tasks`)
   - Personal LLM replies (NEVER cached as shared keys!)
2. Redis is strictly an optional, ephemeral read-through replica for read-hot DB
   queries, following the fixed 5-step resilience order:
   - Step 1: Only wrap confirmed read-hot DB queries.
   - Step 2: Store replica with `base_ttl_s + random_jitter_s` so keys do not expire
             at the exact same second.
   - Step 3: Anti-Breakdown / Singleflight (防击穿): On cache miss, only ONE caller
             queries PostgreSQL to rebuild the key; concurrent callers wait for the
             in-flight result instead of stampeding PostgreSQL.
   - Step 4: Anti-Penetration (防穿透): When PostgreSQL returns `None`, cache a
             short-lived null sentinel (`__MOJING_NULL_SENTINEL__`) for `null_ttl_s`.
   - Step 5: Anti-Avalanche (防雪崩): When the entire Redis instance is unreachable,
             degrade gracefully to PostgreSQL bounded by a local fallback semaphore
             so the service slows down safely rather than crashing.
================================================================================
"""

from __future__ import annotations

import asyncio
import json
import random
from typing import Any, Awaitable, Callable, TypeVar

from loguru import logger

T = TypeVar("T")

_NULL_SENTINEL = "__MOJING_NULL_SENTINEL__"


class RedisCacheReplica:
    """Read-through Redis replica with Singleflight (防击穿), Null Sentinel (防穿透),
    TTL Jitter, and Redis-down Fallback Semaphore (防雪崩).
    """

    def __init__(
        self,
        redis_client: Any = None,
        *,
        redis_url: str | None = None,
        key_prefix: str = "mojing:replica:",
        default_ttl_s: int = 300,
        max_jitter_s: int = 60,
        null_ttl_s: int = 30,
        db_fallback_max_concurrency: int = 32,
    ) -> None:
        self._redis_client = redis_client
        self._redis_url = redis_url
        self._key_prefix = key_prefix
        self._default_ttl_s = max(1, int(default_ttl_s))
        self._max_jitter_s = max(0, int(max_jitter_s))
        self._null_ttl_s = max(1, int(null_ttl_s))
        self._inflight: dict[str, asyncio.Future[Any]] = {}
        self._inflight_lock = asyncio.Lock()
        self._db_semaphore = asyncio.Semaphore(max(1, int(db_fallback_max_concurrency)))

    async def _get_redis(self) -> Any:
        if self._redis_client is not None:
            return self._redis_client
        if not self._redis_url:
            return None
        try:
            import redis.asyncio as aioredis

            self._redis_client = aioredis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_timeout=2.0,
                socket_connect_timeout=1.5,
            )
            return self._redis_client
        except Exception as exc:
            logger.warning("RedisCacheReplica failed to connect redis_url={}: {}", self._redis_url, exc)
            return None

    def _full_key(self, key: str) -> str:
        return f"{self._key_prefix}{key}"

    def _compute_ttl_with_jitter(self, base_ttl_s: int | None = None) -> int:
        base = max(1, int(self._default_ttl_s if base_ttl_s is None else base_ttl_s))
        jitter = random.randint(0, self._max_jitter_s) if self._max_jitter_s > 0 else 0
        return base + jitter

    async def get_or_load(
        self,
        key: str,
        loader: Callable[[], Awaitable[T | None]],
        *,
        ttl_s: int | None = None,
    ) -> T | None:
        """Read from Redis replica; on miss, singleflight rebuild from PostgreSQL."""
        full_key = self._full_key(key)
        redis = await self._get_redis()
        if redis is not None:
            try:
                raw = await redis.get(full_key)
                if raw == _NULL_SENTINEL:
                    return None
                if raw is not None:
                    return json.loads(raw)
            except Exception as exc:
                logger.warning("RedisCacheReplica GET failed for key={} (degrading to DB): {}", key, exc)

        is_leader = False
        async with self._inflight_lock:
            fut = self._inflight.get(full_key)
            if fut is None:
                fut = asyncio.get_running_loop().create_future()
                self._inflight[full_key] = fut
                is_leader = True

        if not is_leader:
            return await asyncio.shield(fut)

        try:
            async with self._db_semaphore:
                val = await loader()
            if redis is not None:
                try:
                    if val is None:
                        await redis.set(full_key, _NULL_SENTINEL, ex=self._null_ttl_s)
                    else:
                        await redis.set(
                            full_key,
                            json.dumps(val, ensure_ascii=False),
                            ex=self._compute_ttl_with_jitter(ttl_s),
                        )
                except Exception as exc:
                    logger.warning("RedisCacheReplica SET failed for key={}: {}", key, exc)
            if not fut.done():
                fut.set_result(val)
            return val
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            async with self._inflight_lock:
                if self._inflight.get(full_key) is fut:
                    self._inflight.pop(full_key, None)

    async def invalidate(self, key: str) -> None:
        """Delete a cached replica key after an authoritative PostgreSQL write."""
        redis = await self._get_redis()
        if redis is None:
            return
        try:
            await redis.delete(self._full_key(key))
        except Exception as exc:
            logger.warning("RedisCacheReplica DELETE failed for key={}: {}", key, exc)
