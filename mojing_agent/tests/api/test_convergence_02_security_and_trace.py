"""Ticket 02 TDD boundary & security invariant suite for mojing_agent.

Covers:
  - G-SEC-01 ①: :8003 mandatory internal gateway auth + health/metrics exemptions + strict local benchmark gate
  - G-SEC-01 ②: Stale device ownership rejection (409 DEVICE_OWNERSHIP_STALE, 0 LLM calls) & cross-tenant session isolation
  - G-DATA-03: 100% verbatim X-Trace-Id preservation across tools, Kafka headers, Go callbacks, and Langfuse traces
  - Backend-only TOS signing: zero TOS AK/SK custody or tos SDK calls in mojing_agent
  - G-SEC-02: Hardware mirror vs MiniProgram prompt surface separation rules
  - G-SEC-03: Synchronous account cancellation privacy wipe (DB + local upload disk + in-memory sessions + Redis)
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _build_isolated_server_client(monkeypatch: pytest.MonkeyPatch, token: str = "test-internal-secret-02") -> TestClient:
    """Mount Mojing.api.server:app without triggering live DB/Kafka startup."""
    import Mojing.api.server as server_mod

    monkeypatch.setenv("MOJING_AGENT_PROJECTION_TOKEN", token)
    monkeypatch.setenv("AGENT_RATE_LIMIT_ENABLED", "false")
    monkeypatch.delenv("MOJING_ALLOW_LOCAL_BENCHMARK_DIRECT", raising=False)

    fake_ownership_repo = SimpleNamespace(
        resolve_active=AsyncMock(
            return_value=SimpleNamespace(
                owner_user_id="user-owner-b",
                binding_id="bind-owner-b",
            )
        )
    )
    fake_ingress = SimpleNamespace(
        submit_user_turn=AsyncMock(side_effect=AssertionError("LLM ingress must not be called on rejected requests")),
        submit_user_message=AsyncMock(side_effect=AssertionError("LLM ingress must not be called on rejected requests")),
        submit_system_activation=AsyncMock(return_value="ing-1"),
    )
    fake_container = SimpleNamespace(
        hardware_ownership_repo=fake_ownership_repo,
        main_session_ingress=fake_ingress,
        image_repo=None,
        delivery=None,
        agent_pg_db=None,
        session_repo=None,
        db=None,
        sessions=None,
    )
    monkeypatch.setattr(server_mod, "startup", AsyncMock(return_value=None))
    monkeypatch.setattr(server_mod, "shutdown", AsyncMock(return_value=None))
    server_mod.app.state.container = fake_container
    return TestClient(server_mod.app)


def test_g_sec_01_direct_8003_blocked_without_internal_token_and_health_exempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _build_isolated_server_client(monkeypatch, token="sec01-shared-token") as client:
        trace_id = "trace-g-sec-01-direct-probe"
        for method, path in [
            ("POST", "/agent/ingress"),
            ("GET", "/agent/personal-docs"),
            ("POST", "/internal/cabinet/barcode"),
            ("POST", "/agent/sessions/s-probe/abort"),
        ]:
            t0 = time.perf_counter()
            resp = client.request(
                method,
                path,
                headers={"X-Trace-Id": trace_id},
                json={"message": "hello"} if method == "POST" else None,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            assert resp.status_code in (401, 403), f"{method} {path} returned {resp.status_code}"
            assert elapsed_ms <= 50.0, f"{method} {path} took {elapsed_ms:.2f}ms (> 50ms)"
            assert resp.headers.get("X-Trace-Id") == trace_id

        # Health & Prometheus endpoints must remain unauthenticated
        for health_path in ["/health", "/metrics"]:
            h_resp = client.get(health_path)
            assert h_resp.status_code != 401
            assert h_resp.status_code != 403

        # Valid X-Mojing-Internal-Token passes the gateway auth gate on active internal routes
        authed_resp = client.post(
            "/agent/sessions/s-probe/abort",
            headers={"X-Mojing-Internal-Token": "sec01-shared-token", "X-Trace-Id": trace_id},
        )
        assert authed_resp.status_code == 200
        assert authed_resp.headers.get("X-Trace-Id") == trace_id

        # Retired dead routes must be unmounted (404 even when authenticated)
        for dead_method, dead_path in [
            ("GET", "/agent/history"),
            ("GET", "/mojing/chat/sessions/s-probe/messages"),
            ("POST", "/chat/sessions/s-probe/abort"),
            ("POST", "/internal/deep-report/regenerate"),
            ("POST", "/internal/cabinet/recognize"),
        ]:
            dead_resp = client.request(
                dead_method,
                dead_path,
                headers={"X-Mojing-Internal-Token": "sec01-shared-token", "X-Trace-Id": trace_id},
            )
            assert dead_resp.status_code == 404, f"{dead_method} {dead_path} still mounted ({dead_resp.status_code})"


def test_g_sec_01_local_benchmark_bypass_requires_explicit_env_and_header_and_non_prod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _build_isolated_server_client(monkeypatch, token="sec01-shared-token") as client:
        # Header alone without env switch must still fail 401
        r1 = client.post(
            "/agent/sessions/bench-sess/abort",
            headers={"X-Mojing-Direct-Benchmark": "virtual-mirror-local"},
        )
        assert r1.status_code == 401

        # Env switch + benchmark header in dev/local passes
        monkeypatch.setenv("MOJING_ALLOW_LOCAL_BENCHMARK_DIRECT", "true")
        monkeypatch.setenv("ENV", "development")
        r2 = client.post(
            "/agent/sessions/bench-sess/abort",
            headers={"X-Mojing-Direct-Benchmark": "virtual-mirror-local"},
        )
        assert r2.status_code == 200

        # In production env, bypass is strictly disabled even if env switch is set
        monkeypatch.setenv("ENV", "production")
        r3 = client.post(
            "/agent/sessions/bench-sess/abort",
            headers={"X-Mojing-Direct-Benchmark": "virtual-mirror-local"},
        )
        assert r3.status_code == 401


def test_g_sec_01_stale_device_ownership_rejected_and_history_requires_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _build_isolated_server_client(monkeypatch, token="sec01-shared-token") as client:
        headers = {
            "Authorization": "Bearer sec01-shared-token",
            "X-Trace-Id": "trace-stale-device-01",
        }
        # Mirror dev-1 is now bound to user-owner-b (bind-owner-b), so delayed event carrying user-owner-a must 409!
        t0 = time.perf_counter()
        stale_resp = client.post(
            "/agent/ingress",
            headers=headers,
            json={
                "message_type": "user_message",
                "source": "device",
                "prompt_surface": "device",
                "device_id": "dev-1",
                "session_key": "main:dev-1",
                "user_id": "user-owner-a",
                "owner_user_id": "user-owner-a",
                "binding_id": "bind-owner-a",
                "message": "帮我看看护肤柜",
                "delivery": {"mode": "sse", "format": "openai_compatible"},
            },
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert stale_resp.status_code == 409
        assert elapsed_ms <= 50.0
        assert stale_resp.json()["code"] == "DEVICE_OWNERSHIP_STALE"


@pytest.mark.asyncio
async def test_g_sec_01_session_store_evicts_memory_on_any_tenant_change() -> None:
    from Mojing.llm.messages import UserMessage
    from Mojing.storage.session_store import SessionStore

    fake_llm = MagicMock()
    fake_main_agent = SimpleNamespace(
        make_context_builder=AsyncMock(return_value=MagicMock()),
        make_tool_registry=MagicMock(return_value=MagicMock()),
    )
    fake_repo = SimpleNamespace(
        load_messages=AsyncMock(return_value=([], 0)),
        load_compression_state=AsyncMock(return_value=(0, "")),
    )
    store = SessionStore(llm=fake_llm, main_agent=fake_main_agent, session_repo=fake_repo)
    loop_a = await store.get_or_create("main:shared-sess", "tenant-a", device_scoped_history=False)
    loop_a.messages.append(UserMessage(content="A 的私密过敏史"))

    loop_b = await store.get_or_create("main:shared-sess", "tenant-b", device_scoped_history=False)
    assert loop_b is not loop_a
    assert loop_b.messages == []


@pytest.mark.asyncio
async def test_g_data_03_verbatim_trace_id_across_tools_kafka_callback_and_langfuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from Mojing.api.request_link import RequestLink, bind as bind_request_link, reset as reset_request_link
    from Mojing.infra.langfuse_client import MojingTelemetry, _normalize_otel_trace_id
    from Mojing.runtime.kafka.kafka_adapter import KafkaEnvelopePublisher
    from Mojing.runtime.obligations.actions import (
        ACTION_GENERATE_DEEP_REPORT,
        build_obligation_runtime_task,
    )
    from Mojing.services.image_download import fresh_download_url
    from Mojing.tools.deep_research import DeepResearchTool
    from Mojing.tools.skin_diary_generation import GenerateSkinDiaryTool

    upstream_trace = "trace-g-data-03-e2e_verbatim-998877"
    tok = bind_request_link(RequestLink(trace_id=upstream_trace, user_id="u-trace-1"))
    try:
        # 1) DeepResearchTool preserves upstream trace_id verbatim
        dr_tool = DeepResearchTool(
            document_repo=SimpleNamespace(get=AsyncMock(return_value="# Profile")),
            runtime_task_repo=None,
            skin_profile_repo=None,
            dedupe_window_s=0,
        )
        with patch(
            "Mojing.tools.deep_research.resolve_latest_skin_profile_context",
            AsyncMock(
                return_value={
                    "skin_analysis_summary": "干敏肌",
                    "image_analysis_task_id": "ia-1",
                    "source_image_url": "https://cdn.example/face.jpg",
                }
            ),
        ):
            dr_task = await dr_tool.prepare_task(
                query="生成深度报告", tenant_key="u-trace-1", session_key="main:s1"
            )
        assert not hasattr(dr_task, "ok")
        assert dr_task.trace_id == upstream_trace

        # 2) GenerateSkinDiaryTool preserves upstream trace_id verbatim
        sd_tool = GenerateSkinDiaryTool(
            document_repo=SimpleNamespace(get=AsyncMock(return_value="# USER.md\n干敏肌")),
            runtime_task_repo=None,
            skin_profile_repo=None,
            dedupe_window_s=0,
        )
        with patch(
            "Mojing.tools.skin_diary_generation.resolve_latest_skin_profile_context",
            AsyncMock(
                return_value={
                    "skin_analysis_summary": "干敏肌",
                    "image_analysis_task_id": "ia-1",
                    "source_image_url": "https://cdn.example/face.jpg",
                }
            ),
        ):
            sd_task = await sd_tool.prepare_task(
                query="生成今日护肤日记", tenant_key="u-trace-1", session_key="main:s1"
            )
        assert not hasattr(sd_task, "ok")
        assert sd_task.trace_id == upstream_trace

        # 3) Obligation deep report dispatch preserves upstream trace_id
        obl_task = build_obligation_runtime_task(
            {
                "obligation_id": "obl-123",
                "action_type": ACTION_GENERATE_DEEP_REPORT,
                "payload": {"user_query": "生成报告", "session_id": "main:s1"},
                "evidence": {},
            },
            tenant_key="u-trace-1",
            source_session_key="main:s1",
            profile_id="prof-1",
            source_task_id="src-task-1",
            user_profile="干敏肌",
            skin_profile_context={"skin_analysis_summary": "干敏肌"},
        )
        assert obl_task is not None
        assert obl_task.task.trace_id == upstream_trace

        # 4) KafkaEnvelopePublisher emits BOTH trace_id and X-Trace-Id headers verbatim
        produced_calls: list[dict] = []

        class _FakeProducer:
            def produce(self, **kwargs):
                produced_calls.append(kwargs)
                cb = kwargs.get("callback")
                if cb:
                    cb(None, SimpleNamespace(partition=lambda: 0, offset=lambda: 1))

            def flush(self, _t):
                return 0

        pub = KafkaEnvelopePublisher(
            topic="deep_research",
            producer_config={},
            producer_factory=lambda _cfg: _FakeProducer(),
        )
        pub.start()
        pub.publish(
            {
                "event_type": "deep_research.requested",
                "schema_version": "1.0",
                "trace_id": upstream_trace,
                "idempotency_key": "idem-1",
                "producer": "mojing_agent",
                "task_id": "task-1",
            }
        )
        kafka_headers = {k: v.decode("utf-8") for k, v in produced_calls[0]["headers"]}
        assert kafka_headers["trace_id"] == upstream_trace
        assert kafka_headers["X-Trace-Id"] == upstream_trace

        # 5) fresh_download_url forwards X-Trace-Id and sets trust_env=False
        monkeypatch.setenv("BACKEND_SERVICE_BASE_URL", "http://127.0.0.1:8011")
        monkeypatch.setenv("MOJING_AGENT_PROJECTION_TOKEN", "tok-1")
        captured_http: dict = {}

        class _FakeAsyncClient:
            def __init__(self, **kwargs):
                captured_http["client_kwargs"] = kwargs

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, *, headers=None, json=None):
                captured_http["url"] = url
                captured_http["headers"] = dict(headers or {})
                captured_http["json"] = json
                req = httpx.Request("POST", url)
                return httpx.Response(200, json={"code": 0, "data": {"download_url": "https://signed.example/img.jpg"}}, request=req)

        with patch("httpx.AsyncClient", _FakeAsyncClient):
            dl = await fresh_download_url("https://api.example/api/mojing/media/assets/11111111-1111-1111-1111-111111111111")
        assert dl == "https://signed.example/img.jpg"
        assert captured_http["client_kwargs"].get("trust_env") is False
        assert captured_http["headers"].get("X-Trace-Id") == upstream_trace

        # 6) Langfuse deterministic OTel trace ID + verbatim x_trace_id metadata
        otel_int = _normalize_otel_trace_id(upstream_trace)
        assert otel_int is not None and otel_int > 0
        captured_obs: dict = {}
        fake_lf_client = SimpleNamespace(
            start_observation=lambda **kwargs: (
                captured_obs.update(kwargs) or SimpleNamespace(trace_id="deadbeef" * 4)
            )
        )
        tel = MojingTelemetry.__new__(MojingTelemetry)
        tel._enabled = True
        tel._client = fake_lf_client
        tel._clean_root_otel_context = MagicMock()
        tel._clean_root_otel_context.return_value.__enter__ = MagicMock(return_value=None)
        tel._clean_root_otel_context.return_value.__exit__ = MagicMock(return_value=False)
        tel._propagate_trace_attrs = MagicMock()
        tel._propagate_trace_attrs.return_value.__enter__ = MagicMock(return_value=None)
        tel._propagate_trace_attrs.return_value.__exit__ = MagicMock(return_value=False)
        root_span = tel.start_trace(
            trace_id=upstream_trace,
            user_id="u-trace-1",
            session_id="main:s1",
            input_text="hi",
            prompt_surface="app",
        )
        assert captured_obs["metadata"]["x_trace_id"] == upstream_trace
        assert captured_obs["metadata"]["trace_id"] == upstream_trace
        assert root_span.trace_id == "deadbeef" * 4
        assert getattr(root_span, "_mojing_x_trace_id", "") == upstream_trace
    finally:
        reset_request_link(tok)


@pytest.mark.asyncio
async def test_tos_single_point_key_custody_no_local_tos_sdk_in_agent() -> None:
    import Mojing.runtime.executors.deep_report as dr_exec

    assert not hasattr(dr_exec, "_presign_tos_object")
    assert not hasattr(dr_exec, "_load_tos_settings")

    env_example = (Path(__file__).resolve().parents[2] / ".env.example").read_text(encoding="utf-8")
    assert "TOS_ACCESS_KEY" not in env_example
    assert "TOS_SECRET_KEY" not in env_example

    fetchrow_calls: list[str] = []

    class _FakeConn:
        async def fetchrow(self, sql: str, *_args):
            fetchrow_calls.append(sql)
            if "WHERE id = $1::uuid" in sql:
                return {"object_key": "photos/u1/face.jpg", "media_url": ""}
            return None

    class _FakeAcquire:
        async def __aenter__(self):
            return _FakeConn()

        async def __aexit__(self, *args):
            return False

    fake_db = SimpleNamespace(acquire_readonly=lambda **_kw: _FakeAcquire())
    call_idx = 0

    async def _side_effect_refresh(raw_url: str = "", **kwargs):
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            return ""
        if kwargs.get("object_key") == "photos/u1/face.jpg":
            return "https://tos-signed.example/photos/u1/face.jpg?X-Tos-Signature=ok"
        return ""

    with patch(
        "Mojing.services.image_download.fresh_download_url",
        AsyncMock(side_effect=_side_effect_refresh),
    ) as mock_refresh:
        resolved = await dr_exec._resolve_reachable_image_url(
            fake_db,
            "11111111-1111-1111-1111-111111111111",
            "http://127.0.0.1:8000/api/mojing/media/assets/22222222-2222-2222-2222-222222222222",
        )
    assert resolved.startswith("https://tos-signed.example/")
    assert mock_refresh.await_count == 2
    assert len(fetchrow_calls) == 1


def test_g_sec_02_device_prompt_explicitly_forbids_touch_screen_phrases() -> None:
    from Mojing.config import load_stable_sections

    device_prompt = "\n".join(load_stable_sections(prompt_surface="device"))
    for forbidden in ("点击下方卡片", "上传一张照片", "下滑页面"):
        assert forbidden in device_prompt  # Explicitly listed as forbidden rule in device Agent.md
    assert "小程序" in device_prompt


@pytest.mark.asyncio
async def test_g_sec_03_privacy_wipe_cleans_db_disk_memory_and_redis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from Mojing.api.routes import personal_docs, task_actions
    from Mojing.rag.ingest_worker import PersonalDocIngestWorker

    monkeypatch.setenv("MOJING_AGENT_PROJECTION_TOKEN", "wipe-secret-03")
    monkeypatch.setattr(personal_docs, "_UPLOAD_DIR", tmp_path)

    target_user = str(uuid.uuid4())
    other_user = str(uuid.uuid4())

    # Seed local personal-doc files for both target_user and other_user
    target_dir = tmp_path / target_user
    target_dir.mkdir(parents=True)
    (target_dir / "doc1_medical.pdf").write_bytes(b"%PDF-1.4 mock sensitive report")

    other_dir = tmp_path / other_user
    other_dir.mkdir(parents=True)
    (other_dir / "doc2_keep.pdf").write_bytes(b"%PDF-1.4 keep")

    executed_sql: list[tuple[str, tuple]] = []

    class _FakeTx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeConn:
        def transaction(self):
            return _FakeTx()

        async def fetchval(self, sql: str, *args):
            executed_sql.append((sql, args))
            if "to_regclass" in sql:
                return None
            return 0

        async def execute(self, sql: str, *args):
            executed_sql.append((sql, args))
            return "DELETE 2"

    class _FakeAcquire:
        async def __aenter__(self):
            return _FakeConn()

        async def __aexit__(self, *args):
            return False

    cleared_tenants: list[str] = []
    deleted_redis_keys: list[str] = []

    fake_rag_store = SimpleNamespace(delete_tenant_data=AsyncMock(return_value=4))
    worker = PersonalDocIngestWorker(fake_rag_store)  # type: ignore[arg-type]

    app = FastAPI()
    app.include_router(task_actions.router)
    app.state.personal_rag_store = fake_rag_store
    app.state.ingest_worker = worker
    app.state.container = SimpleNamespace(
        db=SimpleNamespace(acquire=lambda: _FakeAcquire()),
        sessions=SimpleNamespace(clear_tenant_sessions=lambda t: cleared_tenants.append(t)),
    )

    async def _fake_wipe_redis(tenant_key: str) -> int:
        deleted_redis_keys.append(tenant_key)
        return 3

    monkeypatch.setattr(task_actions, "_wipe_agent_redis_keys_for_tenant", _fake_wipe_redis, raising=False)

    client = TestClient(app)
    t0 = time.perf_counter()
    resp = client.post(
        "/internal/agent/privacy/wipe",
        headers={"Authorization": "Bearer wipe-secret-03"},
        json={"user_id": target_user, "tenant_key": target_user},
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert resp.status_code == 200
    assert elapsed_ms <= 1000.0
    body = resp.json()
    assert body["ok"] is True
    assert body["tenant_key"] == target_user
    assert fake_rag_store.delete_tenant_data.await_count == 1
    assert cleared_tenants == [target_user]
    assert deleted_redis_keys == [target_user]
    assert not target_dir.exists()
    assert (other_dir / "doc2_keep.pdf").exists()
    joined_sql = "\n".join(sql for sql, _ in executed_sql)
    for required_table in (
        "agent.agent_documents",
        "agent.agent_memory_entries",
        "agent.agent_media_assets",
        "agent.agent_messages",
        "agent.agent_sessions",
    ):
        assert required_table in joined_sql


def test_g_data_03_hardware_streaming_and_skincare_research_preserve_trace_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from Mojing.api.request_link import RequestLink, bind, reset
    from Mojing.api.turn_streaming import (
        _HardwareChunkBatcher,
        _publish_hardware_dialogue_changed,
    )
    from Mojing.tools.skincare_cabinet import MutateSkincareCabinetTool

    upstream_trace = "trace-g-data-03-hw-cabinet-9988"
    published: list[dict[str, object]] = []

    class _FakePublisher:
        def publish_changed(self, **kwargs):
            published.append(kwargs)

        def publish_chunk(self, **kwargs):
            published.append(kwargs)

    token = bind(RequestLink(trace_id=upstream_trace, user_id="u1"))
    try:
        asyncio.run(
            _publish_hardware_dialogue_changed(
                SimpleNamespace(hardware_dialogue_mq_publisher=_FakePublisher()),
                user_id="u1",
                session_id="main:dev1",
                message_id="msg_1",
                ingress_id="ing_1",
            )
        )
        batcher = _HardwareChunkBatcher(
            _FakePublisher(),
            user_id="u1",
            session_id="main:dev1",
            message_id="msg_1",
            ingress_id="ing_1",
        )
        assert batcher._fields["trace_id"] == upstream_trace
        assert published[0]["trace_id"] == upstream_trace

        submitted_tasks: list[object] = []

        async def _capture_submit(task_env):
            submitted_tasks.append(task_env)
            return "q-1"

        tool = MutateSkincareCabinetTool(
            cabinet_repo=SimpleNamespace(),
            image_repo=SimpleNamespace(get_latest=AsyncMock(return_value="")),
            runtime_task_repo=None,
            runtime_services=SimpleNamespace(submit_task=_capture_submit),
        )
        res = asyncio.run(
            tool.execute(
                action="research_and_add",
                brand="CeraVe",
                product_name="PM乳",
                tenant_key="u1",
                session_key="s1",
            )
        )
        assert res.ok is True
        assert len(submitted_tasks) == 1
        assert submitted_tasks[0].trace_id == upstream_trace
    finally:
        reset(token)


def test_langfuse_root_trace_keeps_32hex_id_and_scores_with_normalized_id() -> None:
    from Mojing.api.request_link import normalize_trace_id
    from Mojing.infra.langfuse_client import MojingTelemetry

    raw_x_trace = "trace-g-data-03-langfuse-score"
    expected_hex = normalize_trace_id(raw_x_trace)
    captured: list[dict[str, object]] = []

    class _FakeRoot:
        def __init__(self):
            self.trace_id = expected_hex
            self.metadata = {}

        def end(self):
            return None

    class _FakeClient:
        def start_observation(self, **kwargs):
            captured.append({"obs": kwargs})
            return _FakeRoot()

        def create_score(self, **kwargs):
            captured.append({"score": kwargs})

    lf = MojingTelemetry.__new__(MojingTelemetry)
    lf._enabled = True
    lf._client = _FakeClient()
    lf._propagate_trace_attrs = lambda **kw: contextlib.nullcontext()
    lf._clean_root_otel_context = lambda tid: contextlib.nullcontext()

    root = lf.start_trace(
        trace_id=raw_x_trace,
        session_id="sess-1",
        user_id="user-1",
        input_text="hi",
    )
    assert root.trace_id == expected_hex
    assert getattr(root, "_mojing_x_trace_id", "") == raw_x_trace
    assert captured[0]["obs"]["metadata"]["x_trace_id"] == raw_x_trace

    lf.score_trace_by_id(raw_x_trace, scores={"user_no_correction": 0})
    assert captured[1]["score"]["trace_id"] == expected_hex


def test_g_sec_03_privacy_wipe_blocks_traversal_preserves_neighbor_and_fails_on_redis_error(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from Mojing.api.routes import personal_docs as personal_docs_mod
    from Mojing.api.routes import task_actions

    monkeypatch.setenv("MOJING_AGENT_PROJECTION_TOKEN", "wipe-secret-03")
    monkeypatch.setattr(personal_docs_mod, "_UPLOAD_DIR", tmp_path)

    # 1. Path traversal / dot segment must be rejected
    app = FastAPI()
    app.include_router(task_actions.router)
    app.state.container = SimpleNamespace(db=None, sessions=None, redis_client=None)
    client = TestClient(app)

    for bad_tenant in (".", "..", "user/1", "user*"):
        resp = client.post(
            "/internal/agent/privacy/wipe",
            headers={"Authorization": "Bearer wipe-secret-03"},
            json={"tenant_key": bad_tenant},
        )
        assert resp.status_code == 400

    # 2. Redis wipe must NOT touch neighbor user_10 when wiping user_1, and must raise on Redis failure
    class _FakeRedis:
        def __init__(self, fail_scan: bool = False):
            self.keys = {
                "mojing:cache:user_1": "1",
                "mojing:cache:user_1:profile": "1",
                "mojing:cache:user_10": "keep",
                "mojing:cache:user_10:profile": "keep",
            }
            self.fail_scan = fail_scan

        async def scan_iter(self, match: str = "*", count: int = 200):
            import fnmatch
            if self.fail_scan:
                raise RuntimeError("redis down")
            for k in list(self.keys):
                if fnmatch.fnmatchcase(k, match):
                    yield k

        async def delete(self, *keys: str) -> int:
            removed = 0
            for k in keys:
                if k in self.keys:
                    del self.keys[k]
                    removed += 1
            return removed

    fake_redis = _FakeRedis()
    deleted = asyncio.run(
        task_actions._wipe_agent_redis_keys_for_tenant("user_1", redis_client=fake_redis)
    )
    assert deleted == 2
    assert "mojing:cache:user_10" in fake_redis.keys
    assert "mojing:cache:user_10:profile" in fake_redis.keys

    app.state.container = SimpleNamespace(
        db=None,
        sessions=None,
        redis_client=_FakeRedis(fail_scan=True),
    )
    err_resp = client.post(
        "/internal/agent/privacy/wipe",
        headers={"Authorization": "Bearer wipe-secret-03"},
        json={"tenant_key": "user_1"},
    )
    assert err_resp.status_code >= 500


def test_session_boundary_and_abort_reject_cross_tenant_ownership() -> None:
    from Mojing.api.routes import chat as chat_routes

    app = FastAPI()
    app.include_router(chat_routes.router)
    loop_a = SimpleNamespace(
        history_offset=0,
        absolute_message_count=1,
        messages=["hi"],
        consolidated_from=0,
        interrupt=lambda: None,
    )
    app.state.container = SimpleNamespace(
        agent_pg_db=None,
        session_repo=None,
        session_guard=None,
        sessions=SimpleNamespace(
            _sessions={"main:sess_a": loop_a},
            _session_tenants={"main:sess_a": "user-a"},
        ),
        subagent_store=None,
    )
    client = TestClient(app)

    r1 = client.post(
        "/agent/sessions/sess_a/boundary",
        headers={"X-Tenant-Key": "user-b"},
        json={"tenant_key": "user-b"},
    )
    assert r1.status_code == 403

    r2 = client.post(
        "/agent/sessions/sess_a/abort",
        headers={"X-Tenant-Key": "user-b"},
    )
    assert r2.status_code == 403
