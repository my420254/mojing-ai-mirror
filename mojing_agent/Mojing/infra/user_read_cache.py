from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from loguru import logger

_T = TypeVar("_T")

class _AsyncSingleFlightGroup:

    def __init__(self) -> None:
        self._inflight: dict[str, asyncio.Task[Any]] = {}

    async def do(self, key: str, loader: Callable[[], Awaitable[_T]]) -> _T:
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(loader())
            self._inflight[key] = task

            def _cleanup(done: asyncio.Task[Any], k: str = key) -> None:
                if self._inflight.get(k) is done:
                    self._inflight.pop(k, None)

            task.add_done_callback(_cleanup)
        return await asyncio.shield(task)


_CACHE_SINGLEFLIGHT = _AsyncSingleFlightGroup()

DOC_CACHE_TTL_SECONDS = 600
DOC_CACHE_JITTER_SECONDS = 60
DOC_NULL_TTL_SECONDS = 60

CABINET_CACHE_TTL_SECONDS = 300
CABINET_CACHE_JITTER_SECONDS = 30

_CABINET_SCOPES = ("all", "in_cabinet", "researched_not_recorded")


def document_cache_key(tenant_key: str, doc_name: str) -> str:
    return f"mojing:cache:doc:v1:{str(tenant_key or '').strip()}:{str(doc_name or '').strip()}"


def cabinet_scope_cache_key(user_id: str, scope: str) -> str:
    return f"mojing:cache:cabinet:v1:{str(user_id or '').strip()}:{str(scope or 'in_cabinet').strip()}"


def _with_jitter(base_seconds: int, jitter_seconds: int) -> int:
    if jitter_seconds <= 0:
        return max(1, int(base_seconds))
    return max(1, int(base_seconds) + random.randint(0, int(jitter_seconds)))


async def get_cached_document(
    redis_client: Any | None,
    tenant_key: str,
    doc_name: str,
) -> tuple[bool, str | None]:
    clean_tenant = str(tenant_key or "").strip()
    clean_doc = str(doc_name or "").strip()
    if redis_client is None or not clean_tenant or not clean_doc:
        return False, None
    key = document_cache_key(clean_tenant, clean_doc)
    try:
        raw = await redis_client.get(key)
    except Exception as exc:
        logger.warning("Redis 文档缓存读取降级回源 PG: key={} err={}", key, exc)
        return False, None
    if raw is None:
        return False, None
    try:
        envelope = json.loads(raw)
        if not isinstance(envelope, dict) or "exists" not in envelope:
            return False, None
        if not envelope["exists"]:
            return True, None
        content = envelope.get("content")
        return True, str(content) if content is not None else ""
    except (TypeError, ValueError) as exc:
        logger.warning("Redis 文档缓存反序列化失败，回源 PG: key={} err={}", key, exc)
        return False, None


async def set_cached_document(
    redis_client: Any | None,
    tenant_key: str,
    doc_name: str,
    content: str | None,
) -> None:
    clean_tenant = str(tenant_key or "").strip()
    clean_doc = str(doc_name or "").strip()
    if redis_client is None or not clean_tenant or not clean_doc:
        return
    key = document_cache_key(clean_tenant, clean_doc)
    if content is None:
        payload = json.dumps({"exists": False}, ensure_ascii=False)
        ttl = DOC_NULL_TTL_SECONDS
    else:
        payload = json.dumps({"exists": True, "content": content}, ensure_ascii=False)
        ttl = _with_jitter(DOC_CACHE_TTL_SECONDS, DOC_CACHE_JITTER_SECONDS)
    try:
        await redis_client.set(key, payload, ex=ttl)
    except Exception as exc:
        logger.warning("Redis 文档缓存回填失败: key={} err={}", key, exc)


async def invalidate_cached_document(
    redis_client: Any | None,
    tenant_key: str,
    doc_name: str,
) -> None:
    clean_tenant = str(tenant_key or "").strip()
    clean_doc = str(doc_name or "").strip()
    if redis_client is None or not clean_tenant or not clean_doc:
        return
    key = document_cache_key(clean_tenant, clean_doc)
    try:
        await redis_client.delete(key)
    except Exception as exc:
        logger.warning("Redis 文档缓存失效删除失败: key={} err={}", key, exc)


async def get_cached_cabinet_scope(
    redis_client: Any | None,
    user_id: str,
    scope: str,
) -> list[dict[str, Any]] | None:
    clean_uid = str(user_id or "").strip()
    if redis_client is None or not clean_uid:
        return None
    key = cabinet_scope_cache_key(clean_uid, scope)
    try:
        raw = await redis_client.get(key)
    except Exception as exc:
        logger.warning("Redis 护肤柜列表缓存读取降级回源 PG: key={} err={}", key, exc)
        return None
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [dict(item) for item in parsed if isinstance(item, dict)]
        return None
    except (TypeError, ValueError) as exc:
        logger.warning("Redis 护肤柜列表缓存反序列化失败，回源 PG: key={} err={}", key, exc)
        return None


async def set_cached_cabinet_scope(
    redis_client: Any | None,
    user_id: str,
    scope: str,
    products: list[dict[str, Any]],
) -> None:
    clean_uid = str(user_id or "").strip()
    if redis_client is None or not clean_uid:
        return
    key = cabinet_scope_cache_key(clean_uid, scope)
    payload = json.dumps(products, ensure_ascii=False, default=str)
    ttl = _with_jitter(CABINET_CACHE_TTL_SECONDS, CABINET_CACHE_JITTER_SECONDS)
    try:
        await redis_client.set(key, payload, ex=ttl)
    except Exception as exc:
        logger.warning("Redis 护肤柜列表缓存回填失败: key={} err={}", key, exc)


async def invalidate_cached_cabinet(
    redis_client: Any | None,
    user_id: str,
) -> None:
    clean_uid = str(user_id or "").strip()
    if redis_client is None or not clean_uid:
        return
    keys = [cabinet_scope_cache_key(clean_uid, scope) for scope in _CABINET_SCOPES]
    try:
        await redis_client.delete(*keys)
    except Exception as exc:
        logger.warning("Redis 护肤柜缓存批量失效失败: user_id={} err={}", clean_uid, exc)


async def get_or_load_document(
    redis_client: Any | None,
    tenant_key: str,
    doc_name: str,
    loader: Callable[[], Awaitable[str | None]],
) -> str | None:
    clean_tenant = str(tenant_key or "").strip()
    clean_doc = str(doc_name or "").strip()
    if not clean_tenant or not clean_doc:
        return None
    hit, cached = await get_cached_document(redis_client, clean_tenant, clean_doc)
    if hit:
        return cached
    key = document_cache_key(clean_tenant, clean_doc)

    async def _load_and_fill() -> str | None:
        hit_inner, cached_inner = await get_cached_document(
            redis_client, clean_tenant, clean_doc
        )
        if hit_inner:
            return cached_inner
        content = await loader()
        await set_cached_document(redis_client, clean_tenant, clean_doc, content)
        return content

    return await _CACHE_SINGLEFLIGHT.do(f"doc:{key}", _load_and_fill)


async def get_or_load_cabinet_scope(
    redis_client: Any | None,
    user_id: str,
    scope: str,
    loader: Callable[[], Awaitable[list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    clean_uid = str(user_id or "").strip()
    clean_scope = str(scope or "in_cabinet").strip()
    if not clean_uid:
        return []
    cached = await get_cached_cabinet_scope(redis_client, clean_uid, clean_scope)
    if cached is not None:
        return cached
    key = cabinet_scope_cache_key(clean_uid, clean_scope)

    async def _load_and_fill() -> list[dict[str, Any]]:
        cached_inner = await get_cached_cabinet_scope(
            redis_client, clean_uid, clean_scope
        )
        if cached_inner is not None:
            return cached_inner
        items = await loader()
        await set_cached_cabinet_scope(redis_client, clean_uid, clean_scope, items)
        return items

    return await _CACHE_SINGLEFLIGHT.do(f"cabinet:{key}", _load_and_fill)
