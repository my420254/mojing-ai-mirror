"""Red-Green-Refactor tests for ADR-0010 Ticket 01: stateless Redis signals, dynamic A/B, Prometheus & drain."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from Mojing.infra import ab_experiment, eval_rubrics, llm_obs


class _FakeAsyncRedis:
    def __init__(self, *, fail: bool = False) -> None:
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.fail = fail

    async def get(self, key: str) -> str | None:
        if self.fail:
            raise ConnectionError("redis down")
        return self.kv.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        if self.fail:
            raise ConnectionError("redis down")
        self.kv[key] = value
        return True

    async def hgetall(self, key: str) -> dict[str, str]:
        if self.fail:
            raise ConnectionError("redis down")
        return dict(self.hashes.get(key, {}))


@pytest.mark.asyncio
async def test_stateless_cross_instance_session_backlink_via_redis() -> None:
    eval_rubrics.clear_session_trace_history_for_tests()
    redis = _FakeAsyncRedis()
    scored: list[dict[str, Any]] = []

    class _FakeTelemetry:
        def score_trace_by_id(self, trace_id: str, *, session_id: str, scores: dict[str, Any]) -> None:
            scored.append({"trace_id": trace_id, "session_id": session_id, "scores": scores})

    tel = _FakeTelemetry()
    # Instance A records turn 1
    res1 = await eval_rubrics.detect_and_backlink_session_signals_async(
        tel,
        session_id="sess_multi_worker",
        current_trace_id="trace_a1",
        current_user_message="今天北京紫外线强吗需要涂防晒吗",
        user_corrected=False,
        redis_client=redis,
    )
    assert res1 == {"corrected_prev_trace_id": None, "reformulated_prev_trace_id": None}

    # Simulate routing turn 2 to Instance B (empty in-memory dict)
    eval_rubrics.clear_session_trace_history_for_tests()
    res2 = await eval_rubrics.detect_and_backlink_session_signals_async(
        tel,
        session_id="sess_multi_worker",
        current_trace_id="trace_b2",
        current_user_message="今天北京紫外线强吗要不要涂防晒",
        user_corrected=False,
        redis_client=redis,
    )
    assert res2["reformulated_prev_trace_id"] == "trace_a1"
    assert len(scored) == 1
    assert scored[0]["trace_id"] == "trace_a1"
    assert "user_reformulated_next_turn" in scored[0]["scores"]

    # Redis outage gracefully falls back to in-memory without raising
    broken_redis = _FakeAsyncRedis(fail=True)
    res3 = await eval_rubrics.detect_and_backlink_session_signals_async(
        tel,
        session_id="sess_fallback",
        current_trace_id="trace_c1",
        current_user_message="我的护肤品怎么搭配比较好",
        user_corrected=False,
        redis_client=broken_redis,
    )
    assert res3["corrected_prev_trace_id"] is None


@pytest.mark.asyncio
async def test_dynamic_ab_overrides_from_redis_without_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOJING_AB_PROMPT_ENABLED", "0")
    ab_experiment.clear_ab_override_cache_for_tests()
    redis = _FakeAsyncRedis()
    redis.hashes["mojing:ab:overrides"] = {
        "prompt_advisor_ab:enabled": "1",
        "prompt_advisor_ab:ratio": "1.0",
    }

    variants_on = await ab_experiment.evaluate_experiments_async(
        tenant_key="user_123", redis_client=redis
    )
    assert variants_on["prompt_advisor_ab"] == "treatment"

    # Instant rollback to 0% without restarting process
    redis.hashes["mojing:ab:overrides"]["prompt_advisor_ab:ratio"] = "0.0"
    ab_experiment.clear_ab_override_cache_for_tests()
    variants_off = await ab_experiment.evaluate_experiments_async(
        tenant_key="user_123", redis_client=redis
    )
    assert variants_off["prompt_advisor_ab"] == "control"


def test_prometheus_exports_ab_exposures_and_proxy_events() -> None:
    llm_obs.observe_ab_exposure("prompt_advisor_ab", "treatment")
    llm_obs.observe_ab_tool_event("prompt_advisor_ab", "treatment", "thumbs_down")
    llm_obs.observe_ab_outcome("prompt_advisor_ab", "treatment", "cancelled")

    prom_text = llm_obs.render_prometheus()
    assert "mojing_ab_exposures_total" in prom_text
    assert "mojing_ab_proxy_events_total" in prom_text
    assert 'event="thumbs_down"' in prom_text
    assert 'event="turn_abandoned"' in prom_text


def test_health_probes_sanitized_and_readyz_draining_lifecycle() -> None:
    from Mojing.api.server import app

    client = TestClient(app)
    orig_container = getattr(app.state, "container", None)
    orig_draining = getattr(app.state, "draining", False)
    try:
        app.state.container = object()
        app.state.draining = False

        r_health = client.get("/health")
        assert r_health.status_code == 200
        assert "active_sessions" not in r_health.json()

        r_healthz = client.get("/healthz")
        assert r_healthz.status_code == 200
        assert r_healthz.json()["ok"] is True

        r_ready = client.get("/readyz")
        assert r_ready.status_code == 200
        assert r_ready.json()["ready"] is True

        app.state.draining = True
        r_drain = client.get("/readyz")
        assert r_drain.status_code == 503
        assert r_drain.json()["ready"] is False
        assert r_drain.json()["reason"] == "draining"

        app.state.draining = False
        app.state.container = None
        r_uninit = client.get("/readyz")
        assert r_uninit.status_code == 503
        assert r_uninit.json()["reason"] == "not_initialized"
    finally:
        app.state.container = orig_container
        app.state.draining = orig_draining


@pytest.mark.asyncio
async def test_shutdown_drains_inflight_requests_before_stopping_container(monkeypatch: pytest.MonkeyPatch) -> None:
    from Mojing.api import server

    events: list[str] = []

    class _FakeLimiter:
        def __init__(self) -> None:
            self.inflight = 1

        def get_metrics(self) -> dict[str, Any]:
            return {"current_inflight": self.inflight}

    class _FakeContainer:
        async def stop(self) -> None:
            events.append("container_stopped")

    limiter = _FakeLimiter()
    orig_limiter = server.app.state.rate_limiter
    orig_container = getattr(server.app.state, "container", None)
    orig_draining = getattr(server.app.state, "draining", False)
    monkeypatch.setenv("MOJING_SHUTDOWN_DRAIN_SECONDS", "1.0")
    try:
        server.app.state.rate_limiter = limiter
        server.app.state.container = _FakeContainer()
        server.app.state.draining = False

        async def _finish_inflight() -> None:
            await asyncio.sleep(0.15)
            events.append("inflight_finished")
            limiter.inflight = 0

        t = asyncio.create_task(_finish_inflight())
        await server.shutdown()
        await t

        assert server.app.state.draining is True
        assert events == ["inflight_finished", "container_stopped"]
    finally:
        server.app.state.rate_limiter = orig_limiter
        server.app.state.container = orig_container
        server.app.state.draining = orig_draining
