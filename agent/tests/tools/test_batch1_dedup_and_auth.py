from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.api.routes.chat import router as chat_router  # noqa: E402
from Mojing.config import make_backend_agent_projection_token  # noqa: E402
from Mojing.dream import protocol as dream_proto  # noqa: E402
from Mojing.harness.readiness.base import normalize_status as base_normalize_status  # noqa: E402
from Mojing.infra.json_utils import json_or_none as canonical_json_or_none, parse_json_dict  # noqa: E402
from Mojing.memory import ledger as mem_ledger  # noqa: E402
from Mojing.runtime import session_loop, timing  # noqa: E402
from Mojing.runtime.kafka import (  # noqa: E402
    deep_research_contract,
    skin_analysis_contract,
    skin_diary_contract,
    skincare_cabinet_contract,
)
from Mojing.safety.untrusted import truncate_tool_output_for_llm as canonical_trunc  # noqa: E402
from Mojing.storage import memory_repo, runtime_task_helpers  # noqa: E402
from Mojing.subagent import runtime as subagent_rt  # noqa: E402
from Mojing.tools.device_command import DeviceCommandTool  # noqa: E402
from Mojing.tools.device_status import DeviceStatusTool  # noqa: E402
from Mojing.workitem import protocol as workitem_proto  # noqa: E402


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import httpx

            req = httpx.Request("POST", "http://127.0.0.1/internal/agent")
            resp = httpx.Response(self.status_code, request=req)
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req, response=resp)

    def json(self) -> dict:
        return self._payload


class TestBatch1DedupAndAuthFixes(unittest.IsolatedAsyncioTestCase):
    def test_canonical_single_source_of_truth_helpers(self) -> None:
        self.assertIs(session_loop.truncate_tool_output_for_llm, canonical_trunc)
        self.assertIs(dream_proto.now_ms, timing.now_ms)
        self.assertIs(mem_ledger.now_ms, timing.now_ms)
        self.assertIs(subagent_rt.now_ms, timing.now_ms)
        self.assertIs(workitem_proto.now_ms, timing.now_ms)

        for mod in (
            deep_research_contract,
            skin_analysis_contract,
            skin_diary_contract,
            skincare_cabinet_contract,
        ):
            self.assertIs(mod.utc_now, timing.utc_now)

        self.assertIs(runtime_task_helpers.json_or_none, canonical_json_or_none)
        self.assertIs(runtime_task_helpers.parse_json, parse_json_dict)
        self.assertIs(memory_repo.parse_json, parse_json_dict)

        self.assertEqual(base_normalize_status(""), "")
        self.assertEqual(runtime_task_helpers.normalize_status(""), "queued")
        self.assertEqual(runtime_task_helpers.normalize_status("waiting_external"), "wait_external")
        self.assertEqual(base_normalize_status("noop"), "succeeded")
        self.assertFalse((ROOT / "Mojing/tools/load_skill.py").exists())

    def test_projection_token_reads_primary_and_fallback_env(self) -> None:
        with patch.dict("os.environ", {"MOJING_AGENT_PROJECTION_TOKEN": "", "AGENT_PROJECTION_TOKEN": "tok-fb"}, clear=False):
            self.assertEqual(make_backend_agent_projection_token(), "tok-fb")
        with patch.dict("os.environ", {"MOJING_AGENT_PROJECTION_TOKEN": "tok-pri", "AGENT_PROJECTION_TOKEN": "tok-fb"}, clear=False):
            self.assertEqual(make_backend_agent_projection_token(), "tok-pri")

    async def test_device_command_and_status_attach_bearer_header_and_disable_proxy_env(self) -> None:
        seen_posts: list[dict] = []

        class _MockClient:
            def __init__(self, *, timeout=None, trust_env=True, **_kw) -> None:
                self.timeout = timeout
                self.trust_env = trust_env

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, url: str, *, json=None, headers=None):
                seen_posts.append(
                    {"url": url, "json": json, "headers": headers, "trust_env": self.trust_env}
                )
                if "device-commands" in url:
                    return _FakeResponse(
                        200,
                        {"code": "OK", "data": {"status": "ack_success", "command_id": "cmd1"}},
                    )
                return _FakeResponse(
                    200,
                    {"code": 0, "data": {"status": "online", "battery_level": 88}},
                )

        from Mojing.infra.circuit_breaker import CircuitBreaker

        cmd_tool = DeviceCommandTool(
            api_url="http://127.0.0.1:8011/internal/agent/device-commands",
            token="secret-tok",
            circuit_breaker=CircuitBreaker("test_batch1_cmd", failure_threshold=5, recovery_timeout_s=10.0),
        )
        status_tool = DeviceStatusTool(api_url="http://127.0.0.1:8011/internal/agent/device-status", token="secret-tok")

        with patch("httpx.AsyncClient", _MockClient):
            cmd_res = await cmd_tool.execute(
                command="volume_up",
                params={"step": 10},
                tenant_key="u1",
                device_id=42,
                session_key="main:s1",
            )
            st_res = await status_tool.execute(field="battery_level", device_id=42)

        self.assertTrue(cmd_res.ok)
        self.assertTrue(st_res.ok)
        self.assertEqual(len(seen_posts), 2)
        for req in seen_posts:
            self.assertFalse(req["trust_env"])
            self.assertEqual(req["headers"], {"Authorization": "Bearer secret-tok"})

    def test_record_session_boundary_fails_loud_on_db_error_and_drops_legacy_alias(self) -> None:
        class _FailingConn:
            async def fetchrow(self, *_args, **_kwargs):
                raise RuntimeError("pg down")

        class _FailingCtx:
            async def __aenter__(self):
                return _FailingConn()

            async def __aexit__(self, *_args):
                return False

        class _FailingDB:
            def acquire(self):
                return _FailingCtx()

        app = FastAPI()
        app.include_router(chat_router)
        app.state.container = SimpleNamespace(agent_pg_db=_FailingDB(), sessions=None)
        client = TestClient(app)

        resp = client.post("/agent/sessions/chat_1/boundary", json={"tenant_key": "u1"})
        self.assertEqual(resp.status_code, 500)
        body = resp.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], -1)
        self.assertIn("record_session_boundary_failed", body["error"])

        # Removed duplicate legacy /agent/boundary route
        legacy_resp = client.post("/agent/boundary", json={"session_id": "chat_1"})
        self.assertEqual(legacy_resp.status_code, 404)


if __name__ == "__main__":
    unittest.main()
