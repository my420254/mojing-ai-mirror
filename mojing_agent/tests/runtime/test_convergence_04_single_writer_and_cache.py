"""Ticket 04 TDD tests for Single-Writer boundary and Python singleflight cache stampede protection.

Covers G-DATA-01 (zero cross-boundary writes) and G-DATA-02 (20-concurrency singleflight, 60s null sentinel, fail-open).
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace


def test_g_data_01_zero_cross_boundary_writes_in_mojing() -> None:
    from script import arch_watchdog

    agent_root = Path(__file__).resolve().parents[2]
    report = arch_watchdog.scan_target(
        agent_root / "Mojing",
        base_dir=agent_root.parent,
    )
    cross_writes = [
        v for v in report.violations if v.rule == arch_watchdog.RULE_CROSS_BOUNDARY_WRITE
    ]
    assert cross_writes == [], f"Expected 0 cross_boundary_table_write, got: {cross_writes}"


def test_g_data_02_python_singleflight_20_concurrent_misses_hit_pg_once_and_fail_open() -> None:
    from Mojing.infra.user_read_cache import (
        DOC_NULL_TTL_SECONDS,
        cabinet_scope_cache_key,
        document_cache_key,
        get_or_load_cabinet_scope,
        get_or_load_document,
    )

    class _FakeRedis:
        def __init__(self, fail: bool = False):
            self.store: dict[str, tuple[str, int]] = {}
            self.fail = fail

        async def get(self, key: str):
            if self.fail:
                raise ConnectionError("redis down")
            item = self.store.get(key)
            return item[0] if item else None

        async def set(self, key: str, val: str, ex: int = 60):
            if self.fail:
                raise ConnectionError("redis down")
            self.store[key] = (val, ex)

    # 1. 20 concurrent document misses -> 1 PG load
    redis_ok = _FakeRedis()
    doc_loads = 0

    async def _load_doc() -> str | None:
        nonlocal doc_loads
        doc_loads += 1
        await asyncio.sleep(0.01)
        return "# 皮肤百科首页\n干敏肌"

    async def _run_20_docs():
        t0 = time.perf_counter()
        results = await asyncio.gather(
            *[
                get_or_load_document(redis_ok, "user-sf-1", "USER.md", _load_doc)
                for _ in range(20)
            ]
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return results, elapsed_ms

    doc_results, doc_ms = asyncio.run(_run_20_docs())
    assert doc_loads == 1
    assert doc_ms <= 80.0
    assert all(r == "# 皮肤百科首页\n干敏肌" for r in doc_results)

    # 2. 20 concurrent missing-doc misses -> 1 PG load + 60s null sentinel
    null_loads = 0

    async def _load_missing() -> str | None:
        nonlocal null_loads
        null_loads += 1
        await asyncio.sleep(0.01)
        return None

    async def _run_20_missing():
        return await asyncio.gather(
            *[
                get_or_load_document(redis_ok, "user-missing", "USER.md", _load_missing)
                for _ in range(20)
            ]
        )

    null_results = asyncio.run(_run_20_missing())
    assert null_loads == 1
    assert all(r is None for r in null_results)
    null_key = document_cache_key("user-missing", "USER.md")
    assert redis_ok.store[null_key][1] == DOC_NULL_TTL_SECONDS
    assert json.loads(redis_ok.store[null_key][0]) == {"exists": False}

    # 3. 20 concurrent cabinet scope misses -> 1 PG load
    cab_loads = 0

    async def _load_cab() -> list[dict]:
        nonlocal cab_loads
        cab_loads += 1
        await asyncio.sleep(0.01)
        return [{"product_id": "p1", "product_name": "特护霜"}]

    async def _run_20_cab():
        return await asyncio.gather(
            *[
                get_or_load_cabinet_scope(redis_ok, "user-sf-1", "in_cabinet", _load_cab)
                for _ in range(20)
            ]
        )

    cab_results = asyncio.run(_run_20_cab())
    assert cab_loads == 1
    assert all(len(r) == 1 and r[0]["product_id"] == "p1" for r in cab_results)
    assert cabinet_scope_cache_key("user-sf-1", "in_cabinet") in redis_ok.store

    # 4. Redis disconnect -> graceful fail-open to PG (still singleflighted)
    redis_down = _FakeRedis(fail=True)
    down_loads = 0

    async def _load_on_down() -> str | None:
        nonlocal down_loads
        down_loads += 1
        await asyncio.sleep(0.005)
        return "pg-fallback-ok"

    async def _run_20_down():
        return await asyncio.gather(
            *[
                get_or_load_document(redis_down, "user-sf-down", "USER.md", _load_on_down)
                for _ in range(20)
            ]
        )

    down_results = asyncio.run(_run_20_down())
    assert down_loads == 1
    assert all(r == "pg-fallback-ok" for r in down_results)
