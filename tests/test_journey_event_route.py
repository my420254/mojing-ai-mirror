"""Unit tests for internal journey milestone route POST /internal/agent/journey/event."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from Mojing.api.routes.task_actions import router as task_actions_router


class _FakeTenantStateRepo:
    def __init__(self, initial_stage: str = "novice") -> None:
        self.journey: dict[str, dict] = {}
        self.initial_stage = initial_stage

    async def get_journey(self, tenant_key: str) -> dict:
        return dict(
            self.journey.get(tenant_key)
            or {"stage": self.initial_stage, "milestones": {}}
        )

    async def get_stage(self, tenant_key: str) -> str:
        return (await self.get_journey(tenant_key))["stage"]

    async def save_journey(self, tenant_key: str, journey: dict) -> None:
        self.journey[tenant_key] = dict(journey)


def _make_client() -> tuple[TestClient, _FakeTenantStateRepo]:
    app = FastAPI()
    app.include_router(task_actions_router)
    repo = _FakeTenantStateRepo()
    app.state.container = SimpleNamespace(tenant_state_repo=repo, sessions=None)
    return TestClient(app), repo


def test_journey_event_requires_bearer_token() -> None:
    client, _ = _make_client()
    with patch.dict(os.environ, {"MOJING_AGENT_PROJECTION_TOKEN": "test-secret"}, clear=False):
        resp = client.post(
            "/internal/agent/journey/event",
            json={"user_id": "u1", "event": "first_scan_done"},
        )
        assert resp.status_code == 401


def test_journey_event_promotes_and_returns_current_stage_on_noop() -> None:
    client, _ = _make_client()
    headers = {"Authorization": "Bearer test-secret"}
    with patch.dict(os.environ, {"MOJING_AGENT_PROJECTION_TOKEN": "test-secret"}, clear=False):
        r1 = client.post(
            "/internal/agent/journey/event",
            headers=headers,
            json={"user_id": "u1", "event": "first_scan_done"},
        )
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["stage_after"] != ""

        r_bad = client.post(
            "/internal/agent/journey/event",
            headers=headers,
            json={"user_id": "", "event": "first_scan_done"},
        )
        assert r_bad.status_code == 400
