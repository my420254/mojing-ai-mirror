"""Unit tests for Batch D: Production Hardening & High-Frequency Interview Gaps.

Verifies:
1. SSE streaming heartbeat ping (: ping\n\n) emitted on inactivity.
2. Two-tiered ScopeLockRegistry supporting cross-Pod Redis lease lock and in-process fallback.
3. TurnTokenBudget shared token pool with runaway subtask circuit breaking.
"""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock

from simpleclaw.runtime.scope_lock import ScopeLockRegistry
from simpleclaw.runtime.turn_budget import (
    TurnTokenBudget,
    get_current_turn_budget,
    reset_current_turn_budget,
    set_current_turn_budget,
)


class TestSSEHeartbeat(unittest.IsolatedAsyncioTestCase):
    async def test_queue_timeout_emits_sse_ping_comment(self):
        """Simulate SSE event stream generating ': ping\n\n' on inactivity."""
        queue: asyncio.Queue[str | None] = asyncio.Queue()

        async def _mock_event_stream():
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    yield b": ping\n\n"
                    continue
                if item is None:
                    break
                yield item.encode()

        gen = _mock_event_stream()

        # Wait for timeout heartbeat
        first_event = await gen.__anext__()
        self.assertEqual(first_event, b": ping\n\n", "Should emit SSE comment ping on timeout")

        # Now put real data
        await queue.put("data: hello\n\n")
        second_event = await gen.__anext__()
        self.assertEqual(second_event, b"data: hello\n\n")

        # Close stream
        await queue.put(None)
        with self.assertRaises(StopAsyncIteration):
            await gen.__anext__()


class TestTwoTieredScopeLock(unittest.IsolatedAsyncioTestCase):
    async def test_fallback_to_local_asyncio_lock_when_no_redis(self):
        registry = ScopeLockRegistry(redis_client=None, redis_url=None)
        entered = False

        async with registry.hold("tenant_1:session_1"):
            entered = True

        self.assertTrue(entered)

    async def test_redis_distributed_lease_acquired_and_released(self):
        mock_redis = MagicMock()
        mock_redis.set = AsyncMock(return_value=True)
        mock_redis.eval = AsyncMock(return_value=1)

        registry = ScopeLockRegistry(redis_client=mock_redis, lease_ttl_s=120)

        async with registry.hold("scope_test_1"):
            # Redis set NX PX must be invoked
            mock_redis.set.assert_called_once()
            args, kwargs = mock_redis.set.call_args
            self.assertEqual(args[0], "lock:scope:scope_test_1")
            self.assertTrue(kwargs.get("nx"))
            self.assertEqual(kwargs.get("px"), 120000)

        # Redis eval Lua must be invoked to release
        mock_redis.eval.assert_called_once()
        eval_args, _ = mock_redis.eval.call_args
        self.assertEqual(eval_args[2], "lock:scope:scope_test_1")

    async def test_python_redis_lock_watchdog_auto_renewal(self):
        """Verify ScopeLockRegistry uses python-redis-lock with auto_renewal=True watchdog."""
        from unittest.mock import patch

        mock_sync_redis = MagicMock()
        # Ensure it's recognized as a synchronous redis client (not a coroutine function)
        mock_sync_redis.set = MagicMock(return_value=True)
        registry = ScopeLockRegistry(
            sync_redis_client=mock_sync_redis,
            lease_ttl_s=15,
            auto_renewal=True,
        )

        mock_lock_instance = MagicMock()
        mock_lock_instance.acquire.return_value = True

        with patch("redis_lock.Lock", return_value=mock_lock_instance) as mock_lock_cls:
            async with registry.hold("worker_task_scope_99"):
                mock_lock_cls.assert_called_once_with(
                    mock_sync_redis,
                    name="scope:worker_task_scope_99",
                    expire=15,
                    auto_renewal=True,
                )
                mock_lock_instance.acquire.assert_called_once()
            mock_lock_instance.release.assert_called_once()

    async def test_lock_timeout_does_not_enter_critical_section(self):
        from unittest.mock import patch

        from simpleclaw.runtime.scope_lock import ScopeLockTimeout

        mock_sync_redis = MagicMock()
        mock_sync_redis.set = MagicMock(return_value=True)
        registry = ScopeLockRegistry(
            sync_redis_client=mock_sync_redis,
            lease_ttl_s=15,
            acquire_timeout_s=1,
            auto_renewal=True,
        )
        mock_lock_instance = MagicMock()
        mock_lock_instance.acquire.return_value = False
        entered = False
        with patch("redis_lock.Lock", return_value=mock_lock_instance):
            with self.assertRaises(ScopeLockTimeout):
                async with registry.hold("busy_scope"):
                    entered = True
        self.assertFalse(entered)
        mock_lock_instance.release.assert_not_called()

    async def test_redis_error_does_not_enter_critical_section(self):
        from unittest.mock import patch

        from simpleclaw.runtime.scope_lock import ScopeLockTimeout

        mock_sync_redis = MagicMock()
        mock_sync_redis.set = MagicMock(return_value=True)
        registry = ScopeLockRegistry(sync_redis_client=mock_sync_redis, lease_ttl_s=15)
        entered = False
        with patch("redis_lock.Lock", side_effect=RuntimeError("redis down")):
            with self.assertRaises(ScopeLockTimeout):
                async with registry.hold("broken_redis_scope"):
                    entered = True
        self.assertFalse(entered)


class TestRedisCacheReplica(unittest.IsolatedAsyncioTestCase):
    async def test_singleflight_anti_breakdown_and_jitter(self):
        """10 concurrent cache misses for the same key must only hit PostgreSQL loader ONCE."""
        from Mojing.infra.cache_replica import RedisCacheReplica

        store: dict[str, str] = {}
        set_ttls: list[int] = []
        mock_redis = MagicMock()

        async def _get(k: str):
            return store.get(k)

        async def _set(k: str, v: str, ex: int = 0):
            store[k] = v
            set_ttls.append(ex)
            return True

        mock_redis.get = AsyncMock(side_effect=_get)
        mock_redis.set = AsyncMock(side_effect=_set)

        replica = RedisCacheReplica(
            redis_client=mock_redis,
            default_ttl_s=300,
            max_jitter_s=60,
            null_ttl_s=30,
        )

        db_call_count = 0

        async def _slow_pg_loader():
            nonlocal db_call_count
            db_call_count += 1
            await asyncio.sleep(0.05)
            return {"cabinet_count": 10, "skin_type": "dry"}

        # Fire 10 concurrent requests on cold cache
        results = await asyncio.gather(
            *[replica.get_or_load("user_1001:cabinet", _slow_pg_loader) for _ in range(10)]
        )
        self.assertEqual(db_call_count, 1, "Singleflight must coalesce 10 concurrent misses into 1 DB query")
        for r in results:
            self.assertEqual(r, {"cabinet_count": 10, "skin_type": "dry"})
        self.assertEqual(len(set_ttls), 1)
        self.assertGreaterEqual(set_ttls[0], 300)
        self.assertLessEqual(set_ttls[0], 360)

    async def test_null_sentinel_anti_penetration(self):
        """Non-existent DB records must cache a short-TTL null sentinel to prevent cache penetration."""
        from Mojing.infra.cache_replica import RedisCacheReplica

        store: dict[str, str] = {}
        set_ttls: list[int] = []
        mock_redis = MagicMock()

        async def _get(k: str):
            return store.get(k)

        async def _set(k: str, v: str, ex: int = 0):
            store[k] = v
            set_ttls.append(ex)
            return True

        mock_redis.get = AsyncMock(side_effect=_get)
        mock_redis.set = AsyncMock(side_effect=_set)

        replica = RedisCacheReplica(redis_client=mock_redis, null_ttl_s=25)
        db_call_count = 0

        async def _empty_pg_loader():
            nonlocal db_call_count
            db_call_count += 1
            return None

        res1 = await replica.get_or_load("ghost_user:profile", _empty_pg_loader)
        res2 = await replica.get_or_load("ghost_user:profile", _empty_pg_loader)
        self.assertIsNone(res1)
        self.assertIsNone(res2)
        self.assertEqual(db_call_count, 1, "Second lookup for non-existent key must hit null sentinel, not DB")
        self.assertEqual(set_ttls[0], 25)

    async def test_redis_down_anti_avalanche_fallback(self):
        """When Redis crashes, requests must degrade gracefully to PostgreSQL without raising."""
        from Mojing.infra.cache_replica import RedisCacheReplica

        broken_redis = MagicMock()
        broken_redis.get = AsyncMock(side_effect=ConnectionError("Redis cluster down"))
        broken_redis.set = AsyncMock(side_effect=ConnectionError("Redis cluster down"))

        replica = RedisCacheReplica(redis_client=broken_redis, db_fallback_max_concurrency=8)

        async def _pg_loader():
            return {"status": "from_postgres"}

        res = await replica.get_or_load("user_1:status", _pg_loader)
        self.assertEqual(res, {"status": "from_postgres"})


class TestTurnTokenBudget(unittest.TestCase):
    def test_budget_consumption_and_subtask_blocking(self):
        budget = TurnTokenBudget(max_tokens=1000)

        ok = budget.consume(400)
        self.assertTrue(ok)
        self.assertFalse(budget.is_exceeded)
        allowed, reason = budget.check_subtask_dispatch("image_analysis")
        self.assertTrue(allowed)
        self.assertEqual(reason, "OK")

        ok = budget.consume(700)
        self.assertFalse(ok)
        self.assertTrue(budget.is_exceeded)

        allowed, reason = budget.check_subtask_dispatch("subagent_dispatch")
        self.assertFalse(allowed)
        self.assertIn("单轮 Token 预算超额熔断", reason)
        self.assertIn("已拒绝派发新子任务 'subagent_dispatch'", reason)

    def test_observe_provider_usage_uses_billable_tokens(self):
        budget = TurnTokenBudget(max_tokens=1000)
        self.assertTrue(budget.observe_provider_usage(input_tokens=400, output_tokens=50))
        self.assertEqual(budget.used_tokens, 450)
        self.assertFalse(budget.observe_provider_usage(input_tokens=500, output_tokens=60))
        self.assertTrue(budget.is_exceeded)
        allowed, reason = budget.check_subtask_dispatch("subagent_dispatch")
        self.assertFalse(allowed)

    def test_contextvar_propagation(self):
        self.assertIsNone(get_current_turn_budget())
        budget = TurnTokenBudget(max_tokens=5000)
        tok = set_current_turn_budget(budget)
        try:
            self.assertIs(get_current_turn_budget(), budget)
        finally:
            reset_current_turn_budget(tok)
        self.assertIsNone(get_current_turn_budget())

    def test_production_turn_budget_allows_cached_prefix_steps_before_trip(self):
        # Single Volcengine cached-prefix step (~19k input tokens) must not trip
        # a multi-step turn budget (131072), while runaway loops still circuit-break.
        budget = TurnTokenBudget(max_tokens=131072)
        for _ in range(3):
            self.assertTrue(budget.observe_provider_usage(input_tokens=18800, output_tokens=200))
            allowed, _ = budget.check_subtask_dispatch("image_analysis")
            self.assertTrue(allowed)
        for _ in range(5):
            budget.observe_provider_usage(input_tokens=19000, output_tokens=200)
        self.assertTrue(budget.is_exceeded)
        allowed, _ = budget.check_subtask_dispatch("image_analysis")
        self.assertFalse(allowed)


if __name__ == "__main__":
    unittest.main()
