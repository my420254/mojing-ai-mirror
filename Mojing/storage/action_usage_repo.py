"""面向高成本持久化业务动作的租户级使用频次计数器（Redis 自动过期计数）。"""

from __future__ import annotations

import hashlib
from typing import Any

from loguru import logger

_ACTION_USAGE_PREFIX = "mojing:action_usage:v1:"
_ACTION_USAGE_TTL_S = 48 * 3600


class ActionUsageRepository:
    """读写 Redis 中的租户业务动作配额使用计数（已从 PostgreSQL 迁出）。"""

    def __init__(self, db: Any = None, *, redis_client: Any | None = None) -> None:
        self._db = db
        self._redis = redis_client
        self._mem: dict[str, dict[str, int]] = {}

    async def incr_submitted(self, tenant_key: str, action_key: str) -> None:
        await self._incr(tenant_key, action_key, column="submitted_count")

    async def incr_succeeded(self, tenant_key: str, action_key: str) -> None:
        await self._incr(tenant_key, action_key, column="succeeded_count")

    async def incr_failed(self, tenant_key: str, action_key: str) -> None:
        await self._incr(tenant_key, action_key, column="failed_count")

    async def get_counts(self, tenant_key: str, action_key: str) -> dict[str, int]:
        uid = _usage_id(tenant_key, action_key)
        if self._redis is not None:
            try:
                raw = await self._redis.hgetall(f"{_ACTION_USAGE_PREFIX}{uid}")
                if raw:
                    def _get(k: str) -> int:
                        v = raw.get(k) or raw.get(k.encode()) or 0
                        return int(v)
                    return {
                        "submitted_count": _get("submitted_count"),
                        "succeeded_count": _get("succeeded_count"),
                        "failed_count": _get("failed_count"),
                    }
            except Exception as exc:
                logger.debug("action_usage redis get_counts skipped: {}", exc)
        entry = self._mem.get(uid) or {}
        return {
            "submitted_count": int(entry.get("submitted_count", 0)),
            "succeeded_count": int(entry.get("succeeded_count", 0)),
            "failed_count": int(entry.get("failed_count", 0)),
        }

    async def _incr(self, tenant_key: str, action_key: str, *, column: str) -> None:
        if not tenant_key or not action_key:
            return
        if column not in {"submitted_count", "succeeded_count", "failed_count"}:
            return
        uid = _usage_id(tenant_key, action_key)
        if self._redis is not None:
            rkey = f"{_ACTION_USAGE_PREFIX}{uid}"
            try:
                await self._redis.hincrby(rkey, column, 1)
                await self._redis.expire(rkey, _ACTION_USAGE_TTL_S)
                return
            except Exception as exc:
                logger.debug("action_usage redis get_counts skipped: {}", exc)
        bucket = self._mem.setdefault(
            uid, {"submitted_count": 0, "succeeded_count": 0, "failed_count": 0}
        )
        bucket[column] = bucket.get(column, 0) + 1


def _usage_id(tenant_key: str, action_key: str) -> str:
    return hashlib.sha256(f"{tenant_key}:{action_key}".encode()).hexdigest()[:32]
