"""TenantStateRepository — 轻量租户状态存储（Redis + 内存兜底，已从 PG 表下线）。"""

from __future__ import annotations

import json
from typing import Any

from loguru import logger

_USER_STATE_PREFIX = "mojing:user_state:v1:"
_USER_STATE_TTL_S = 30 * 86400


class TenantStateRepository:
    """读写用户阶段状态（Redis 缓存为主，无 Redis 时退化为进程内字典）。"""

    def __init__(self, db: Any = None, *, redis_client: Any | None = None) -> None:
        self._db = db
        self._redis = redis_client
        self._mem: dict[str, dict[str, Any]] = {}

    async def get_state(self, tenant_key: str) -> dict[str, Any]:
        uid = str(tenant_key or "").strip()
        if not uid:
            return {}
        if self._redis is not None:
            try:
                raw = await self._redis.get(f"{_USER_STATE_PREFIX}{uid}")
                if raw:
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8", errors="ignore")
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        return parsed
            except Exception as exc:
                logger.debug("tenant_state redis get skipped: {}", exc)
        return dict(self._mem.get(uid) or {})

    async def set_state(self, tenant_key: str, state: dict[str, Any]) -> None:
        uid = str(tenant_key or "").strip()
        if not uid:
            return
        payload = dict(state or {})
        self._mem[uid] = payload
        if self._redis is not None:
            try:
                await self._redis.set(
                    f"{_USER_STATE_PREFIX}{uid}",
                    json.dumps(payload, ensure_ascii=False),
                    ex=_USER_STATE_TTL_S,
                )
            except Exception as exc:
                logger.debug("tenant_state redis get skipped: {}", exc)

    async def update_state(self, tenant_key: str, patch: dict[str, Any]) -> dict[str, Any]:
        cur = await self.get_state(tenant_key)
        cur.update(dict(patch or {}))
        await self.set_state(tenant_key, cur)
        return cur
