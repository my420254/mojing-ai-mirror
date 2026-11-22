"""Task 1 TDD boundary & concurrency tests: strict Redis ToolResultCache & unified weather cache."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from Mojing.agent.turn_orchestrator import _run_weather_lane
from Mojing.infra.tool_cache import ToolResultCache, compute_tool_call_hash


class AtomicFakeRedis:
    """Minimal async Redis fake supporting atomic SET NX EX, GET, DELETE."""

    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self._data.get(key)

    async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self._data:
            return False
        self._data[key] = value
        return True

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self._data:
                del self._data[key]
                removed += 1
        return removed


class BrokenRedis:
    async def get(self, key: str):
        raise ConnectionError("redis down")

    async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None):
        raise ConnectionError("redis down")

    async def delete(self, *keys: str):
        raise ConnectionError("redis down")


@pytest.mark.asyncio
async def test_tool_cache_has_no_process_local_ttl_fallback():
    cache = ToolResultCache(redis_client=None)
    assert not hasattr(cache, "_local_cache")
    assert not hasattr(cache, "_local_write_states")

    claimed, existing = await cache.claim_write_state("idemp-1", {"status": "in_flight"})
    assert claimed is False
    assert existing is not None
    assert existing.get("error") == "idempotency_ledger_unavailable"


@pytest.mark.asyncio
async def test_write_idempotency_fails_closed_on_redis_error():
    cache = ToolResultCache(redis_client=BrokenRedis())
    claimed, existing = await cache.claim_write_state("idemp-2", {"status": "in_flight"})
    assert claimed is False
    assert existing is not None
    assert existing.get("error") == "idempotency_ledger_unavailable"


@pytest.mark.asyncio
async def test_concurrent_claim_write_state_grants_exactly_one_winner():
    redis = AtomicFakeRedis()
    cache = ToolResultCache(redis_client=redis)

    results = await asyncio.gather(
        *[cache.claim_write_state("same-key", {"status": "in_flight", "worker": i}) for i in range(16)]
    )
    winners = [r for r in results if r[0] is True]
    losers = [r for r in results if r[0] is False]
    assert len(winners) == 1
    assert len(losers) == 15
    assert all(existing is not None and existing.get("status") == "in_flight" for _, existing in losers)


@pytest.mark.asyncio
async def test_get_write_state_reflects_redis_eviction_without_local_stale_shadow():
    redis = AtomicFakeRedis()
    cache = ToolResultCache(redis_client=redis)
    claimed, _ = await cache.claim_write_state("ephemeral-1", {"status": "in_flight"})
    assert claimed is True
    await cache.set_write_state("ephemeral-1", {"status": "succeeded"})
    # Simulate Redis TTL expiration directly on server
    redis._data.clear()
    assert await cache.get_write_state("ephemeral-1") is None


@pytest.mark.asyncio
async def test_node_weather_reuses_query_weather_tool_cache_without_duplicate_api_call():
    redis = AtomicFakeRedis()
    tool_cache = ToolResultCache(redis_client=redis)
    payload = {
        "ok": True,
        "location": "大连",
        "time_scope": "today",
        "user_visible_summary": "大连今天晴，气温12到19℃，紫外线中等。",
    }
    await tool_cache.put(
        "query_weather",
        {"location": "大连", "time_scope": "today"},
        json.dumps(payload, ensure_ascii=False),
        ttl_s=300,
    )

    # Canonical hash must match regardless of optional focus arg
    assert compute_tool_call_hash("query_weather", {"location": "大连", "time_scope": "today", "focus": "skincare"}) == (
        compute_tool_call_hash("query_weather", {"location": "大连", "time_scope": "today"})
    )

    weather_svc = SimpleNamespace(query=AsyncMock(side_effect=AssertionError("must not call external weather API on cache hit")))
    emitted: list[str] = []

    async def on_lane_token(tok: str) -> None:
        emitted.append(tok)

    async def flush_product_gate() -> None:
        pass

    loop = SimpleNamespace(messages=[])
    container = SimpleNamespace(
        weather_service=weather_svc,
        tool_cache=tool_cache,
        redis_client=redis,
    )
    ctx = {
        "container": container,
        "loop": loop,
        "weather_location": "大连",
        "on_lane_token": on_lane_token,
        "flush_product_gate": flush_product_gate,
        "reply_parts": emitted,
        "mark_simple_done": lambda _reply: None,
    }
    await _run_weather_lane(
        message="大连今天天气如何？",
        tenant_key="u-1",
        weather_loc="大连",
        turn_ctx=ctx,
    )
    weather_svc.query.assert_not_called()
    assert "大连" in "".join(emitted)


@pytest.mark.asyncio
async def test_claim_write_state_exposes_stored_succeeded_payload_for_replay():
    redis = AtomicFakeRedis()
    cache = ToolResultCache(redis_client=redis)
    claimed1, _ = await cache.claim_write_state("idemp-replay-1", {"status": "in_flight"})
    assert claimed1 is True
    await cache.set_write_state(
        "idemp-replay-1",
        {"status": "succeeded", "content": '{"ok":true}', "media": [], "metadata": {"step": "done"}},
    )
    claimed2, existing = await cache.claim_write_state("idemp-replay-1", {"status": "in_flight"})
    assert claimed2 is False
    assert existing is not None
    assert existing["status"] == "succeeded"
    assert existing["content"] == '{"ok":true}'
    assert existing["metadata"] == {"step": "done"}
