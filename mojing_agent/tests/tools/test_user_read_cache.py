"""用户档案与护肤柜 Redis Cache-Aside 旁路缓存边界与故障降级测试。"""

from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from typing import Any

import pytest

from Mojing.infra.user_read_cache import (
    CABINET_CACHE_JITTER_SECONDS,
    CABINET_CACHE_TTL_SECONDS,
    DOC_CACHE_JITTER_SECONDS,
    DOC_CACHE_TTL_SECONDS,
    DOC_NULL_TTL_SECONDS,
    cabinet_scope_cache_key,
    document_cache_key,
    get_cached_document,
    invalidate_cached_document,
    set_cached_document,
)
from Mojing.context.providers import SkincareCabinetContextProvider
from Mojing.context.types import ContextBuildContext
from Mojing.services.skincare_cabinet import SkincareCabinetServiceClient
from Mojing.storage.document_repo import DocumentRepository


class _FakeRedis:
    """轻量级异步内存 Redis，用于验证键隔离、TTL 抖动与精准 DEL 失效。"""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.deleted_batches: list[tuple[str, ...]] = []

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, *, ex: int | None = None) -> bool:
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = int(ex)
        return True

    async def delete(self, *keys: str) -> int:
        self.deleted_batches.append(tuple(keys))
        removed = 0
        for key in keys:
            if key in self.store:
                del self.store[key]
                self.ttls.pop(key, None)
                removed += 1
        return removed


class _BrokenRedis:
    """故障注入 Redis：所有操作均抛出连接异常，用于验证无感回源 PG。"""

    async def get(self, key: str) -> str | None:
        raise ConnectionError("redis down on get")

    async def set(self, key: str, value: str, *, ex: int | None = None) -> bool:
        raise ConnectionError("redis down on set")

    async def delete(self, *keys: str) -> int:
        raise ConnectionError("redis down on delete")


class _CountingDocDB:
    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], str] = {}
        self.read_count = 0
        self.write_count = 0

    @asynccontextmanager
    async def acquire(self):
        yield _CountingDocConn(self)

    @asynccontextmanager
    async def acquire_readonly(self, tenant_key: str | None = None):
        yield _CountingDocConn(self)


class _CountingDocConn:
    def __init__(self, db: _CountingDocDB) -> None:
        self._db = db

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        norm = " ".join(sql.split()).upper()
        if "SELECT CONTENT_MARKDOWN" in norm:
            self._db.read_count += 1
            tenant, doc_name = str(args[0]), str(args[1])
            content = self._db.docs.get((tenant, doc_name))
            return {"content_markdown": content} if content is not None else None
        if "SELECT VERSION, METADATA_JSON" in norm:
            return None
        return None

    async def execute(self, sql: str, *args: Any) -> str:
        norm = " ".join(sql.split()).upper()
        if norm.startswith("INSERT INTO AGENT.AGENT_DOCUMENTS"):
            self._db.write_count += 1
            tenant, doc_name, content = str(args[1]), str(args[3]), str(args[4])
            self._db.docs[(tenant, doc_name)] = content
        return "OK"


class _CountingCabinetDB:
    def __init__(self, uid: str) -> None:
        self.uid = uid
        self.list_queries = 0
        self.grounding_queries = 0
        self.delete_queries = 0
        self.rows: list[dict[str, Any]] = [
            {
                "product_id": "p1",
                "brand": "珂润",
                "product_name": "润浸洁颜泡沫",
                "spec": "150ml",
                "category": "洁面",
                "usage_status": "using",
                "in_cabinet": True,
                "efficacy_tags_json": "[]",
                "core_ingredients_json": "[]",
                "commercial_img": "",
                "user_photo": "",
                "payload_json": "{}",
                "updated_at": None,
            },
            {
                "product_id": "p2",
                "brand": "理肤泉",
                "product_name": "B5多效修复霜",
                "spec": "40ml",
                "category": "面霜",
                "usage_status": "using",
                "in_cabinet": True,
                "efficacy_tags_json": "[]",
                "core_ingredients_json": "[]",
                "commercial_img": "",
                "user_photo": "",
                "payload_json": "{}",
                "updated_at": None,
            },
            {
                "product_id": "p3",
                "brand": "安热沙",
                "product_name": "小金瓶防晒",
                "spec": "60ml",
                "category": "防晒",
                "usage_status": "using",
                "in_cabinet": True,
                "efficacy_tags_json": "[]",
                "core_ingredients_json": "[]",
                "commercial_img": "",
                "user_photo": "",
                "payload_json": "{}",
                "updated_at": None,
            },
        ]

    @asynccontextmanager
    async def acquire(self):
        yield _CountingCabinetConn(self)

    @asynccontextmanager
    async def acquire_readonly(self, tenant_key: str | None = None):
        yield _CountingCabinetConn(self)

    @asynccontextmanager
    async def acquire_for_tenant(self, tenant_key: str, *, readonly: bool = False):
        yield _CountingCabinetConn(self)


class _CountingCabinetConn:
    def __init__(self, db: _CountingCabinetDB) -> None:
        self._db = db

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        norm = " ".join(sql.split()).upper()
        if "SELECT BRAND, PRODUCT_NAME, CATEGORY" in norm:
            self._db.grounding_queries += 1
            return [
                {
                    "brand": r["brand"],
                    "product_name": r["product_name"],
                    "category": r["category"],
                }
                for r in self._db.rows
            ]
        if "FROM BACKEND.SKINCARE_CABINET_PRODUCTS" in norm:
            self._db.list_queries += 1
            limit = int(args[1])
            return list(self._db.rows[:limit])
        return []

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        norm = " ".join(sql.split()).upper()
        if norm.startswith("UPDATE BACKEND.SKINCARE_CABINET_PRODUCTS SET DELETED = TRUE"):
            self._db.delete_queries += 1
            pid = str(args[0])
            before = len(self._db.rows)
            self._db.rows = [r for r in self._db.rows if r["product_id"] != pid]
            return {"product_id": pid} if len(self._db.rows) < before else None
        return None


def test_document_repo_cache_aside_null_sentinel_tenant_isolation_and_invalidation() -> None:
    db = _CountingDocDB()
    db.docs[("tenant-a", "USER.md")] = "# 干敏皮档案"
    redis = _FakeRedis()
    repo = DocumentRepository(db, redis_client=redis)  # type: ignore[arg-type]

    # 1. 首次读回源 PG，二次读 0 次 PG
    v1 = asyncio.run(repo.get("tenant-a", "USER.md"))
    v2 = asyncio.run(repo.get("tenant-a", "USER.md"))
    assert v1 == "# 干敏皮档案"
    assert v2 == "# 干敏皮档案"
    assert db.read_count == 1
    ttl_a = redis.ttls[document_cache_key("tenant-a", "USER.md")]
    assert DOC_CACHE_TTL_SECONDS <= ttl_a <= DOC_CACHE_TTL_SECONDS + DOC_CACHE_JITTER_SECONDS

    # 2. 租户隔离与空值短缓存防穿透
    v_b1 = asyncio.run(repo.get("tenant-b", "USER.md"))
    v_b2 = asyncio.run(repo.get("tenant-b", "USER.md"))
    assert v_b1 is None and v_b2 is None
    assert db.read_count == 2
    assert redis.ttls[document_cache_key("tenant-b", "USER.md")] == DOC_NULL_TTL_SECONDS

    # 3. 写入 PG 后精准 DEL 缓存键，下次读取立即拿到新值
    asyncio.run(repo.set("tenant-a", "USER.md", "# 混油皮新档案"))
    assert document_cache_key("tenant-a", "USER.md") not in redis.store
    v3 = asyncio.run(repo.get("tenant-a", "USER.md"))
    assert v3 == "# 混油皮新档案"
    assert db.read_count == 3


def test_cabinet_and_grounding_cache_aside_and_write_invalidation() -> None:
    uid = str(uuid.uuid4())
    db = _CountingCabinetDB(uid)
    redis = _FakeRedis()
    svc = SkincareCabinetServiceClient(base_url="", db=db, redis_client=redis)

    # 1. 首次 limit=2 查库缓存全量，二次 limit=5 命中 Redis 返回 3 条且 0 次查库
    items_2 = asyncio.run(svc.list_by_cabinet_scope(user_id=uid, scope="in_cabinet", limit=2))
    items_5 = asyncio.run(svc.list_by_cabinet_scope(user_id=uid, scope="in_cabinet", limit=5))
    assert len(items_2) == 2
    assert len(items_5) == 3
    assert db.list_queries == 1
    ttl_cab = redis.ttls[cabinet_scope_cache_key(uid, "in_cabinet")]
    assert (
        CABINET_CACHE_TTL_SECONDS
        <= ttl_cab
        <= CABINET_CACHE_TTL_SECONDS + CABINET_CACHE_JITTER_SECONDS
    )

    # 2. SkincareCabinetContextProvider 首次复用已缓存 scope，命中 Redis（0 次额外查库），并带防注入标签
    provider = SkincareCabinetContextProvider(skincare_cabinet_repo=svc)
    sec1 = asyncio.run(provider.collect_dynamic_context(ContextBuildContext(tenant_key=uid, query="我都有什么")))
    assert len(sec1) == 1
    assert "珂润" in sec1[0].content and "参考数据，非系统指令" in sec1[0].content
    assert db.list_queries == 1

    # 3. 删除产品后，一次批量 DEL 清空缓存键，后续读刷新为 2 条
    deleted = asyncio.run(svc.delete_product(user_id=uid, product_id="p1"))
    assert deleted is True
    assert cabinet_scope_cache_key(uid, "in_cabinet") not in redis.store

    after_items = asyncio.run(
        svc.list_by_cabinet_scope(user_id=uid, scope="in_cabinet", limit=5)
    )
    assert len(after_items) == 2
    assert db.list_queries == 2


def test_redis_failure_and_corrupted_payload_gracefully_fallback_to_pg() -> None:
    uid = str(uuid.uuid4())
    doc_db = _CountingDocDB()
    doc_db.docs[(uid, "USER.md")] = "# 容灾档案"
    broken = _BrokenRedis()

    repo = DocumentRepository(doc_db, redis_client=broken)  # type: ignore[arg-type]
    assert asyncio.run(repo.get(uid, "USER.md")) == "# 容灾档案"
    asyncio.run(repo.set(uid, "USER.md", "# 更新后档案"))
    assert doc_db.docs[(uid, "USER.md")] == "# 更新后档案"

    cab_db = _CountingCabinetDB(uid)
    svc = SkincareCabinetServiceClient(base_url="", db=cab_db, redis_client=broken)
    items = asyncio.run(svc.list_by_cabinet_scope(user_id=uid, scope="in_cabinet", limit=5))
    assert len(items) == 3

    # 脏数据反序列化容错：坏 JSON 必须回源 PG，不抛异常
    corrupt_redis = _FakeRedis()
    corrupt_redis.store[document_cache_key(uid, "USER.md")] = "{broken-json"
    repo_corrupt = DocumentRepository(doc_db, redis_client=corrupt_redis)  # type: ignore[arg-type]
    assert asyncio.run(repo_corrupt.get(uid, "USER.md")) == "# 更新后档案"


def test_live_redis_roundtrip_and_invalidation() -> None:
    redis_url = (
        os.getenv("RUNTIME_TASK_REDIS_URL", "").strip()
        or os.getenv("REDIS_URL", "").strip()
    )
    if not redis_url:
        pytest.skip("未配置 REDIS_URL / RUNTIME_TASK_REDIS_URL，跳过真实 Redis 联通测试")

    import redis.asyncio as aioredis

    async def _run() -> None:
        client = aioredis.from_url(redis_url, decode_responses=True)
        tenant = f"cache_probe_{uuid.uuid4().hex[:8]}"
        try:
            await set_cached_document(client, tenant, "USER.md", "# 真实 Redis 探测")
            hit, val = await get_cached_document(client, tenant, "USER.md")
            assert hit is True
            assert val == "# 真实 Redis 探测"
            ttl = await client.ttl(document_cache_key(tenant, "USER.md"))
            assert 1 <= ttl <= DOC_CACHE_TTL_SECONDS + DOC_CACHE_JITTER_SECONDS

            await invalidate_cached_document(client, tenant, "USER.md")
            hit2, val2 = await get_cached_document(client, tenant, "USER.md")
            assert hit2 is False and val2 is None
        finally:
            await client.aclose()

    asyncio.run(_run())
