"""用户高频只读数据 Redis Cache-Aside 旁路缓存模块。

面向 USER.md 用户档案、护肤柜产品列表与产品防幻觉摘要三类低频写高频读数据，
统一遵循先写 PostgreSQL 再精准删除缓存键的旁路缓存模式，并内置随机抖动 TTL、
空值短缓存防穿透与 Redis 故障自动回源降级机制。
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from loguru import logger

_T = TypeVar("_T")

class _AsyncSingleFlightGroup:
    """同进程异步防击穿合并锁：同一键并发回源仅执行一次 loader，并隔离单个调用方取消。"""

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
    """生成用户文档的 Redis 缓存键。

    入参说明:
        tenant_key: 租户唯一标识。
        doc_name: 文档名称，例如 USER.md。

    返回值:
        按租户与文档名严格隔离的 Redis 键名。
    """
    return f"mojing:cache:doc:v1:{str(tenant_key or '').strip()}:{str(doc_name or '').strip()}"


def cabinet_scope_cache_key(user_id: str, scope: str) -> str:
    """生成用户护肤柜按范围过滤列表的 Redis 缓存键。

    入参说明:
        user_id: 用户 UUID。
        scope: 查询范围标识，取值 all、in_cabinet 或 researched_not_recorded。

    返回值:
        按用户与范围隔离的 Redis 键名。
    """
    return f"mojing:cache:cabinet:v1:{str(user_id or '').strip()}:{str(scope or 'in_cabinet').strip()}"


def _with_jitter(base_seconds: int, jitter_seconds: int) -> int:
    """为缓存过期时间叠加随机抖动，避免大批量热点键同时失效引发雪崩。

    入参说明:
        base_seconds: 基础过期秒数。
        jitter_seconds: 随机抖动上限秒数。

    返回值:
        叠加抖动后的正整数过期秒数。
    """
    if jitter_seconds <= 0:
        return max(1, int(base_seconds))
    return max(1, int(base_seconds) + random.randint(0, int(jitter_seconds)))


async def get_cached_document(
    redis_client: Any | None,
    tenant_key: str,
    doc_name: str,
) -> tuple[bool, str | None]:
    """从 Redis 读取用户文档缓存，区分命中空值与未命中两种状态。

    入参说明:
        redis_client: 异步 Redis 客户端，为 None 时直接视作未命中。
        tenant_key: 租户唯一标识。
        doc_name: 文档名称。

    返回值:
        二元组，首元素表示是否命中缓存，次元素为文档正文或 None。
    """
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
    """将用户文档正文或空值哨兵写入 Redis 旁路缓存。

    入参说明:
        redis_client: 异步 Redis 客户端。
        tenant_key: 租户唯一标识。
        doc_name: 文档名称。
        content: 文档正文；为 None 时写入短 TTL 空值哨兵防穿透。
    """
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
    """在 PostgreSQL 文档写入成功后精准删除对应的 Redis 缓存键。

    入参说明:
        redis_client: 异步 Redis 客户端。
        tenant_key: 租户唯一标识。
        doc_name: 文档名称。
    """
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
    """从 Redis 读取指定用户在某范围下的护肤柜完整产品列表缓存。

    入参说明:
        redis_client: 异步 Redis 客户端。
        user_id: 用户 UUID。
        scope: 查询范围标识。

    返回值:
        命中时返回产品字典列表，未命中或异常降级时返回 None。
    """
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
    """将指定用户在某范围下的护肤柜列表写入 Redis 旁路缓存。

    入参说明:
        redis_client: 异步 Redis 客户端。
        user_id: 用户 UUID。
        scope: 查询范围标识。
        products: 标准化后的产品字典列表。
    """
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
    """在护肤柜发生任何写入、确认、替换或删除后，一次性清空该用户的全部护肤柜缓存键。

    入参说明:
        redis_client: 异步 Redis 客户端。
        user_id: 用户 UUID。
    """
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
    """带同进程 singleflight 合并锁、60s 空值哨兵与 Redis 断连降级的文档读取入口。"""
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
    """带同进程 singleflight 合并锁、随机抖动 TTL 与 Redis 断连降级的护肤柜范围读取入口。"""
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
