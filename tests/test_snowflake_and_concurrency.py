"""Unit tests for Multi-Tier Rate Limiter."""

from __future__ import annotations

import pytest

from Mojing.infra.rate_limiter import MultiTierAgentRateLimiter, Priority


@pytest.mark.asyncio
async def test_multi_tier_rate_limiter_tenant_bucket_and_shedding():
    limiter = MultiTierAgentRateLimiter(
        tenant_rate_per_sec=10.0,
        tenant_burst=5,
        model_rpm=1200,
        model_tpm=2_000_000,
        max_global_inflight=10,
        shed_threshold_ratio=0.8,  # Sheds at >= 8 inflight
    )

    # 1. Burst consume 5 tokens for tenant_A -> allowed
    for _ in range(5):
        ok, reason = await limiter.acquire_admission("tenant_A", priority=Priority.NORMAL)
        assert ok is True
        assert reason == "admitted"

    # 6th call from tenant_A rejected by tenant token bucket
    ok6, reason6 = await limiter.acquire_admission("tenant_A", priority=Priority.NORMAL)
    assert ok6 is False
    assert reason6 == "tenant_rate_limit_exceeded"

    # Different tenant_B still allowed (Noisy Neighbor Isolation!)
    ok_b, reason_b = await limiter.acquire_admission("tenant_B", priority=Priority.NORMAL)
    assert ok_b is True
    assert reason_b == "admitted"

    # 2. Priority load shedding: current inflight is 6. Let's add 2 more to reach 8 (>= shed_threshold=8)
    await limiter.acquire_admission("tenant_C", priority=Priority.NORMAL)
    await limiter.acquire_admission("tenant_D", priority=Priority.NORMAL)
    assert limiter.current_inflight >= 8

    # Low-priority background system activation shed
    ok_low, reason_low = await limiter.acquire_admission("tenant_E", priority=Priority.LOW)
    assert ok_low is False
    assert reason_low == "load_shed_low_priority_activation"

    # But High-priority real-time user voice call is STILL admitted!
    ok_high, reason_high = await limiter.acquire_admission("tenant_E", priority=Priority.HIGH)
    assert ok_high is True
    assert reason_high == "admitted"

    # 3. Release admission decrements inflight
    await limiter.release_admission()
    await limiter.release_admission()
    assert limiter.current_inflight < 8


def test_uuidv7_trace_id_generation_and_monotonicity():
    from simpleclaw.runtime.snowflake import next_uuidv7_trace_id, next_uuidv7_str

    t1 = next_uuidv7_trace_id()
    t2 = next_uuidv7_trace_id()
    assert len(t1) == 32
    assert len(t2) == 32
    assert t1 <= t2

    s1 = next_uuidv7_str("inv")
    assert s1.startswith("inv_")
    assert len(s1) == 4 + 32

