"""Production Resilience Loop Tests: Distributed Rate Limiting, Sliding-Window Circuit Breaker, and Prometheus Exporter."""

from __future__ import annotations

import asyncio
import json
import time
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from Mojing.api.server import app, rate_limiter
from Mojing.infra.circuit_breaker import CircuitBreaker, CircuitBreakerOpenException, CircuitState
from Mojing.infra.rate_limiter import MultiTierAgentRateLimiter, Priority, make_rate_limiter
from Mojing.tools.device_command import DeviceCommandTool


class ProductionResilienceTest(unittest.IsolatedAsyncioTestCase):
    async def test_token_bucket_tenant_rate_limiting(self) -> None:
        """Verify that single-tenant burst exhaustion triggers rejection."""
        limiter = MultiTierAgentRateLimiter(
            tenant_rate_per_sec=0.1,
            tenant_burst=3,  # Burst of 3
            model_rpm=1000,
            model_tpm=1_000_000,
            max_global_inflight=10,
        )

        tenant = f"tenant_test_{time.time()}"
        # First 3 requests should pass
        for i in range(3):
            admitted, reason = await limiter.acquire_admission(tenant)
            self.assertTrue(admitted, f"Request {i+1} should be admitted")
            self.assertEqual(reason, "admitted")

        # 4th request must be rejected
        admitted, reason = await limiter.acquire_admission(tenant)
        self.assertFalse(admitted)
        self.assertEqual(reason, "tenant_rate_limit_exceeded")

        # Release the 3 in-flight tokens
        for _ in range(3):
            await limiter.release_admission()
        self.assertEqual(limiter.current_inflight, 0)

    async def test_load_shedding_under_high_concurrency(self) -> None:
        """Verify that when inflight >= 80%, LOW priority tasks are shed while NORMAL tasks pass."""
        limiter = MultiTierAgentRateLimiter(
            tenant_rate_per_sec=10.0,
            tenant_burst=20,
            model_rpm=1000,
            model_tpm=1_000_000,
            max_global_inflight=10,
            shed_threshold_ratio=0.80,  # Threshold = 8
        )

        # Fill inflight up to 8
        for i in range(8):
            admitted, _ = await limiter.acquire_admission(f"tenant_{i}_{time.time()}", priority=Priority.NORMAL)
            self.assertTrue(admitted)
        self.assertEqual(limiter.current_inflight, 8)

        # Low-priority background activation should be shed
        admitted, reason = await limiter.acquire_admission("tenant_bg", priority=Priority.LOW)
        self.assertFalse(admitted)
        self.assertEqual(reason, "load_shed_low_priority_activation")

        # Normal priority user chat should still be admitted up to max_global_inflight
        admitted, reason = await limiter.acquire_admission("tenant_user", priority=Priority.NORMAL)
        self.assertTrue(admitted)
        self.assertEqual(limiter.current_inflight, 9)

        # Cleanup
        for _ in range(9):
            await limiter.release_admission()

    async def test_distributed_redis_lua_token_bucket(self) -> None:
        """Verify Redis Lua token bucket atomic rate limiting with active local Redis."""
        import redis.asyncio as aioredis
        try:
            r = aioredis.from_url("redis://127.0.0.1:6379/0", decode_responses=True)
            await r.ping()
        except Exception:
            self.skipTest("Redis server not available at 127.0.0.1:6379")

        limiter = MultiTierAgentRateLimiter(
            tenant_rate_per_sec=0.2,
            tenant_burst=2,
            redis_client=r,
            key_prefix=f"test:rl:{int(time.time() * 1000)}",
        )

        tenant = "redis_tenant_1"
        # 1st request permitted
        ok1, reason1 = await limiter.acquire_admission(tenant)
        self.assertTrue(ok1)
        self.assertEqual(reason1, "admitted")

        # 2nd request permitted (burst = 2)
        ok2, reason2 = await limiter.acquire_admission(tenant)
        self.assertTrue(ok2)

        # 3rd request rejected atomically by Lua script
        ok3, reason3 = await limiter.acquire_admission(tenant)
        self.assertFalse(ok3)
        self.assertEqual(reason3, "tenant_rate_limit_exceeded")

        await limiter.release_admission()
        await limiter.release_admission()
        await r.aclose()

    async def test_redis_failover_to_memory(self) -> None:
        """Verify that when Redis throws an unexpected connection error, it falls back to memory safely."""
        mock_redis = AsyncMock()
        mock_redis.eval.side_effect = RuntimeError("Redis node network partition")

        limiter = MultiTierAgentRateLimiter(
            tenant_rate_per_sec=1.0,
            tenant_burst=3,
            redis_client=mock_redis,
        )

        admitted, reason = await limiter.acquire_admission("fallback_tenant")
        self.assertTrue(admitted)
        self.assertEqual(reason, "admitted")
        self.assertGreaterEqual(limiter.redis_fallback_count, 1)
        await limiter.release_admission()

    async def test_sliding_window_failure_rate_circuit_breaker(self) -> None:
        """Verify Resilience4j-style sliding window failure rate tripping and half-open probes."""
        # Trip when min_request_threshold=4 and failure_rate >= 50%
        cb = CircuitBreaker(
            "sliding_window_test",
            failure_threshold=10,  # Consecutive threshold high so sliding window triggers
            min_request_threshold=4,
            failure_rate_threshold=0.50,
            window_size_s=10.0,
            recovery_timeout_s=0.2,
            half_open_probes=2,
        )

        call_idx = 0

        async def flappy_downstream():
            nonlocal call_idx
            call_idx += 1
            # 1: success, 2: fail, 3: success, 4: fail -> 2 fails out of 4 (50%) -> trip!
            if call_idx in (2, 4):
                raise ConnectionResetError("flappy connection reset")
            return "success"

        # Call 1: Success
        res1 = await cb.call(flappy_downstream)
        self.assertEqual(res1, "success")
        self.assertEqual(cb.state, CircuitState.CLOSED)

        # Call 2: Fail (1/2 = 50%, but min_requests is 4, so not tripped)
        with self.assertRaises(ConnectionResetError):
            await cb.call(flappy_downstream)
        self.assertEqual(cb.state, CircuitState.CLOSED)

        # Call 3: Success (1/3 = 33%)
        res3 = await cb.call(flappy_downstream)
        self.assertEqual(res3, "success")
        self.assertEqual(cb.state, CircuitState.CLOSED)

        # Call 4: Fail (2/4 = 50% >= failure_rate_threshold, min_requests met -> TRIPS to OPEN)
        with self.assertRaises(ConnectionResetError):
            await cb.call(flappy_downstream)
        self.assertEqual(cb.state, CircuitState.OPEN)
        self.assertEqual(cb.total_trips, 1)

        # Call 5 while OPEN: Fast fails immediately without calling downstream
        with self.assertRaises(CircuitBreakerOpenException):
            await cb.call(flappy_downstream)
        self.assertEqual(call_idx, 4, "Downstream should not be called while OPEN")
        self.assertEqual(cb.total_fast_fails, 1)

        # Wait for recovery timeout (0.2s) -> enters HALF_OPEN
        await asyncio.sleep(0.25)
        self.assertEqual(cb.state, CircuitState.HALF_OPEN)

        # Probe 1 succeeds in HALF_OPEN
        async def healthy_probe():
            return "probe_ok"

        res_probe1 = await cb.call(healthy_probe)
        self.assertEqual(res_probe1, "probe_ok")
        self.assertEqual(cb.state, CircuitState.HALF_OPEN)  # Needs 2 probes

        # Probe 2 succeeds in HALF_OPEN -> transitions back to CLOSED
        res_probe2 = await cb.call(healthy_probe)
        self.assertEqual(res_probe2, "probe_ok")
        self.assertEqual(cb.state, CircuitState.CLOSED)

    async def test_circuit_breaker_fallback_execution(self) -> None:
        """Verify circuit breaker returns fallback value when OPEN without throwing."""
        cb = CircuitBreaker("fallback_test", failure_threshold=1, recovery_timeout_s=5.0)
        cb.trip()
        self.assertEqual(cb.state, CircuitState.OPEN)

        async def fallback_handler():
            return {"status": "degraded", "data": "cached_offline_info"}

        result = await cb.call(AsyncMock(), fallback=fallback_handler)
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(result["data"], "cached_offline_info")

    async def test_device_command_tool_circuit_breaker_graceful_degradation(self) -> None:
        """Verify DeviceCommandTool returns graceful fallback card when circuit breaker is OPEN."""
        breaker = CircuitBreaker("mock_device_breaker", failure_threshold=2, recovery_timeout_s=10.0)
        tool = DeviceCommandTool(
            api_url="http://mock-offline-device:8080/cmd",
            timeout_s=0.1,
            circuit_breaker=breaker,
        )
        tool._device_id = "device_123"

        # Manually trip the breaker
        breaker.trip()
        self.assertEqual(breaker.state, CircuitState.OPEN)

        # Execute command; should fast-fail and return graceful fallback
        result = await tool.execute(command="volume_up")
        self.assertFalse(result.ok)
        payload = json.loads(result.content)
        self.assertEqual(payload["status"], "circuit_breaker_open")
        self.assertIn("自动熔断", payload["error"])

    def test_prometheus_openmetrics_export_and_json_format(self) -> None:
        """Verify /health/metrics exports standard Prometheus text format and JSON on request."""
        client = TestClient(app)

        # 1. Standard Prometheus Scrape
        resp_prom = client.get("/health/metrics")
        self.assertEqual(resp_prom.status_code, 200)
        self.assertIn("text/plain", resp_prom.headers["content-type"])
        text = resp_prom.text
        self.assertIn("# HELP mojing_sessions_active", text)
        self.assertIn("# TYPE mojing_sessions_active gauge", text)
        self.assertIn("mojing_ratelimit_concurrent_inflight", text)
        self.assertIn("mojing_circuit_breaker_state", text)

        # 2. JSON Scrape via query parameter
        resp_json = client.get("/health/metrics?format=json")
        self.assertEqual(resp_json.status_code, 200)
        self.assertIn("application/json", resp_json.headers["content-type"])
        data = resp_json.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["service"], "mojing_agent")
        self.assertIn("rate_limiter", data)
        self.assertIn("circuit_breaker", data)

        # 3. /metrics endpoint alias
        resp_alias = client.get("/metrics")
        self.assertEqual(resp_alias.status_code, 200)
        self.assertIn("text/plain", resp_alias.headers["content-type"])

    async def test_fastapi_ingress_rate_limiting_middleware(self) -> None:
        """Verify POST /agent/ingress rejects spam traffic with HTTP 429."""
        from httpx import ASGITransport, AsyncClient

        tenant = f"spam_attacker_{int(time.time() * 1000)}"
        limiter = app.state.rate_limiter

        # Exhaust burst tokens via acquire_admission directly
        exhausted = False
        for _ in range(int(limiter.tenant_burst) + 5):
            admitted, reason = await limiter.acquire_admission(tenant)
            if not admitted:
                exhausted = True
                break
        self.assertTrue(exhausted, "Tenant bucket should be exhausted")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            resp = await ac.post(
                "/agent/ingress",
                headers={"X-Tenant-Key": tenant},
                json={"message": "hello", "tenant_key": tenant},
            )
            self.assertEqual(resp.status_code, 429)
            self.assertEqual(resp.json()["error"], "tenant_rate_limit_exceeded")
