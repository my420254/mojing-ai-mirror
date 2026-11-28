from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from loguru import logger


class ScopeLockTimeout(TimeoutError):
    pass


class ScopeLockRegistry:

    def __init__(
        self,
        redis_client: Any = None,
        *,
        sync_redis_client: Any = None,
        redis_url: str | None = None,
        lease_ttl_s: int = 30,
        acquire_timeout_s: float = 60.0,
        poll_interval_s: float = 0.2,
        auto_renewal: bool = True,
    ) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._registry_lock = asyncio.Lock()
        self._redis_client = redis_client
        self._sync_redis_client = sync_redis_client
        self._redis_url = redis_url
        self._lease_ttl_s = max(3, int(lease_ttl_s))
        self._lease_ttl_ms = max(3000, int(lease_ttl_s * 1000))
        self._acquire_timeout_s = max(1.0, float(acquire_timeout_s))
        self._poll_interval_s = max(0.05, float(poll_interval_s))
        self._auto_renewal = bool(auto_renewal)

    def _ensure_sync_redis(self) -> Any:
        if self._sync_redis_client is not None:
            return self._sync_redis_client
        if self._redis_client is not None and not inspect.iscoroutinefunction(
            getattr(self._redis_client, "set", None)
        ):
            self._sync_redis_client = self._redis_client
            return self._sync_redis_client
        if not self._redis_url:
            return None
        try:
            import redis as sync_redis

            self._sync_redis_client = sync_redis.Redis.from_url(
                self._redis_url,
                decode_responses=False,
                socket_timeout=5.0,
                socket_connect_timeout=3.0,
            )
            return self._sync_redis_client
        except Exception as exc:
            logger.warning(
                "ScopeLockRegistry failed to connect sync redis_url={}: {}",
                self._redis_url,
                exc,
            )
            return None

    async def get_lock(self, scope_key: str) -> asyncio.Lock:
        async with self._registry_lock:
            lock = self._locks.get(scope_key)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[scope_key] = lock
            return lock

    @asynccontextmanager
    async def hold(self, scope_key: str) -> AsyncIterator[None]:
        local_lock = await self.get_lock(scope_key)
        await local_lock.acquire()

        sync_redis = self._ensure_sync_redis()
        dist_lock: Any = None
        acquired_dist_lock = False

        try:
            if sync_redis is not None:
                try:
                    import redis_lock

                    dist_lock = redis_lock.Lock(
                        sync_redis,
                        name=f"scope:{scope_key}",
                        expire=self._lease_ttl_s,
                        auto_renewal=self._auto_renewal,
                    )
                    acquired_dist_lock = await asyncio.to_thread(
                        dist_lock.acquire,
                        blocking=True,
                        timeout=max(1, int(self._acquire_timeout_s)),
                    )
                    if not acquired_dist_lock:
                        raise ScopeLockTimeout(
                            f"scope lock not acquired within {self._acquire_timeout_s}s: {scope_key}"
                        )
                except ScopeLockTimeout:
                    raise
                except Exception as exc:
                    logger.warning(
                        "ScopeLockRegistry python-redis-lock error scope={} (not running locally): {}",
                        scope_key,
                        exc,
                    )
                    raise ScopeLockTimeout(
                        f"scope lock redis error: {scope_key}"
                    ) from exc

            yield
        finally:
            if acquired_dist_lock and dist_lock is not None:
                try:
                    await asyncio.to_thread(dist_lock.release)
                except Exception as exc:
                    logger.warning(
                        "ScopeLockRegistry python-redis-lock release failed scope={}: {}",
                        scope_key,
                        exc,
                    )
            local_lock.release()
