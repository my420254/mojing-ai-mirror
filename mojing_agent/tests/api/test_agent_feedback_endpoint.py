"""Red-Green-Refactor tests for ADR-0010 Ticket 02: POST /agent/feedback endpoint."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from Mojing.api.server import app
from Mojing.infra import ab_experiment, llm_obs


def test_agent_feedback_requires_internal_auth_and_validates_rating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MOJING_AGENT_PROJECTION_TOKEN", "feedback-secret-token")
    client = TestClient(app)

    # Unauthenticated request rejected
    r_unauth = client.post(
        "/agent/feedback",
        json={"trace_id": "tr_1", "rating": "down"},
    )
    assert r_unauth.status_code == 401

    # Invalid rating rejected
    r_bad = client.post(
        "/agent/feedback",
        headers={"X-Mojing-Internal-Token": "feedback-secret-token"},
        json={"trace_id": "tr_1", "rating": "invalid_val"},
    )
    assert r_bad.status_code in (400, 422)


def test_agent_feedback_records_langfuse_and_prometheus_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MOJING_AGENT_PROJECTION_TOKEN", "feedback-secret-token")
    monkeypatch.setenv("MOJING_AB_PROMPT_ENABLED", "1")
    monkeypatch.setenv("MOJING_AB_PROMPT_RATIO", "1.0")
    ab_experiment.clear_ab_override_cache_for_tests()
    llm_obs.reset_ab_proxy_metrics_for_tests()

    scored: list[dict[str, Any]] = []

    class _FakeTelemetry:
        def score_trace_by_id(self, trace_id: str, *, session_id: str, scores: dict[str, Any]) -> None:
            scored.append({"trace_id": trace_id, "session_id": session_id, "scores": scores})

    orig_container = getattr(app.state, "container", None)
    app.state.container = SimpleNamespace(redis=None)
    monkeypatch.setattr("Mojing.infra.langfuse_client.get_telemetry", lambda: _FakeTelemetry())

    try:
        client = TestClient(app)
        resp = client.post(
            "/agent/feedback",
            headers={
                "X-Mojing-Internal-Token": "feedback-secret-token",
                "X-Tenant-Key": "user_fb_1",
            },
            json={
                "trace_id": "trace_fb_001",
                "session_id": "sess_fb_1",
                "message_id": "msg_fb_1",
                "rating": "down",
                "comment": "回答太慢且没答到点上",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["trace_id"] == "trace_fb_001"
        assert body["rating"] == "down"

        assert len(scored) == 1
        assert scored[0]["trace_id"] == "trace_fb_001"
        assert scored[0]["scores"]["user_thumbs_up_down"][0] == 0

        prom = llm_obs.render_prometheus()
        assert "mojing_ab_proxy_events_total" in prom
        assert 'event="thumbs_down"' in prom
    finally:
        app.state.container = orig_container
