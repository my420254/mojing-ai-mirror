"""Regression tests for root-cause fixes:
1. load_skill scene mode injects skill only once (dynamic_tail) without duplicating full markdown in ToolResult.
2. cron_schedule rejects immediate hardware light control misuse.
3. verify_turn_factuality intercepts fabricated mirror light adjustment claims when device_command did not run.
4. _summarize_messages_for_trace only includes current-turn tool results (no stale Shenyang leak into Beijing turn).
5. PostgresRuntimeTaskRepository.list_active_obligation_tasks SQL template formats without IndexError.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from Mojing.agent.turn_orchestrator import verify_turn_factuality
from Mojing.context.assembler import ContextBuilder
from Mojing.llm.messages import AssistantMessage, SystemMessage, ToolResultMessage, UserMessage
from Mojing.llm.volcengine_chat_model import _summarize_messages_for_trace
from Mojing.skills.base import SkillDescriptor, SkillDocument
from Mojing.storage.postgres_runtime_task_repo import PostgresRuntimeTaskRepository
from Mojing.tools.builtin.skill import LoadSkillTool
from Mojing.tools.cron_tools import CronScheduleTool
from Mojing.utils.cron_time import now_local


class _StubSkillRegistry:
    def __init__(self, name: str, body: str, materialization: str = "scene") -> None:
        self._doc = SkillDocument(
            descriptor=SkillDescriptor(
                name=name,
                description="test skill",
                when_to_use="test",
                materialization=materialization,
                path="/tmp/SKILL.md",
            ),
            body=body,
        )

    def load(self, name: str) -> SkillDocument:
        if name != self._doc.descriptor.name:
            raise KeyError(name)
        return self._doc

    def render_skill_body(self, name: str) -> str:
        return self.load(name).body


def test_load_skill_scene_does_not_duplicate_full_markdown_in_tool_result() -> None:
    big_body = "# 护肤柜场景\n" + ("规则明细 " * 300)
    reg = _StubSkillRegistry("skincare_cabinet", big_body, materialization="scene")
    cb = ContextBuilder(skill_registry=reg)
    tool = LoadSkillTool()
    tool.set_context(context_builder=cb)

    res = asyncio.run(tool.execute(name="skincare_cabinet"))
    assert res.ok is True
    assert "skincare_cabinet" in res.content
    assert len(res.content) < 200, "Scene skill ToolResult must be short, not duplicate full SKILL.md"
    assert "skincare_cabinet" in cb.active_skill_names


def test_cron_schedule_rejects_immediate_device_light_control_misuse() -> None:
    repo = MagicMock()
    repo.add = AsyncMock(return_value="job_should_not_exist")
    tool = CronScheduleTool(repo)

    soon = (now_local() + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S")
    res = asyncio.run(
        tool.execute(
            task="调整魔镜灯光亮度至合适水平，改善当前环境光线",
            mode="once",
            run_at=soon,
            tenant_key="tenant-1",
            session_key="main:s1",
        )
    )
    assert res.ok is False
    payload = json.loads(res.content)
    assert payload["error"] == "cron_not_for_device_control"
    repo.add.assert_not_awaited()


def test_cron_schedule_allows_legitimate_future_reminder() -> None:
    repo = MagicMock()
    repo.add = AsyncMock(return_value="job_ok_1")
    tool = CronScheduleTool(repo)

    later = (now_local() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
    res = asyncio.run(
        tool.execute(
            task="今晚十点提醒我敷补水面膜",
            mode="once",
            run_at=later,
            tenant_key="tenant-1",
            session_key="main:s1",
        )
    )
    assert res.ok is True
    repo.add.assert_awaited_once()


def test_verify_turn_factuality_blocks_unverified_device_light_claim() -> None:
    ok, replacement, failed = verify_turn_factuality(
        "已经马上帮你调整魔镜的灯光啦，现在光线应该会亮一些，你看看是不是舒服多了～",
        [{"tool_name": "cron_schedule", "ok": True, "mode": "once"}],
    )
    assert ok is False
    assert replacement is not None
    assert "未" in replacement or "没有" in replacement
    assert failed is not None and failed["reason"] == "unverified_device_control_claim"

    # When device_command actually succeeded, claim is allowed
    ok2, _, _ = verify_turn_factuality(
        "已经马上帮你调整魔镜的灯光啦，现在光线应该会亮一些～",
        [{"tool_name": "device_command", "ok": True, "status": "executed"}],
    )
    assert ok2 is True


def test_trace_summary_excludes_previous_turn_tool_results() -> None:
    messages = [
        SystemMessage(content="static prefix"),
        SystemMessage(
            content="【当前护肤柜在用清单】珂润洁颜泡沫",
            additional_kwargs={"cache_scope": "dynamic_tail"},
        ),
        UserMessage(content="沈阳今天天气如何"),
        AssistantMessage(content="", tool_calls=[{"id": "c1", "name": "query_weather", "args": {"location": "沈阳"}}]),
        ToolResultMessage(content='{"location_query":"沈阳","temp":"-4"}', tool_call_id="c1", name="query_weather"),
        AssistantMessage(content="沈阳今天晴，-4℃"),
        UserMessage(content="北京明天天气如何"),
    ]
    summary = _summarize_messages_for_trace(messages)
    assert summary["last_user_message"] == "北京明天天气如何"
    assert "current_turn_tool_results" not in summary
    # Ticket 03: Langfuse 全景可视不再截断或丢弃历史消息
    assert "沈阳" in json.dumps(summary, ensure_ascii=False)
    assert "珂润" in (summary.get("dynamic_context") or summary.get("dynamic_context_preview") or "")


@pytest.mark.asyncio
async def test_list_active_obligation_tasks_sql_formats_without_error() -> None:
    conn = MagicMock()
    conn.fetch = AsyncMock(return_value=[])
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=conn)
    cm.__aexit__ = AsyncMock(return_value=None)
    db = MagicMock()
    db.acquire = MagicMock(return_value=cm)

    repo = PostgresRuntimeTaskRepository(db)
    rows = await repo.list_active_obligation_tasks(
        tenant_key="u1", action_keys=("deep_report.handoff",), limit=5
    )
    assert rows == []
    conn.fetch.assert_awaited_once()
    sql = conn.fetch.call_args.args[0]
    assert "'{}'::text[]" in sql


def test_estimate_message_tokens_ignores_base64_image_bytes_and_preserves_active_turn_image() -> None:
    from Mojing.context.assembler import estimate_message_tokens, trim_messages_to_budget

    huge_b64 = "data:image/jpeg;base64," + ("A" * 50_000)
    user_img = UserMessage(
        content=[
            {"type": "text", "text": "添加这个"},
            {"type": "image_url", "image_url": {"url": huge_b64}},
        ]
    )
    est = estimate_message_tokens(user_img)
    assert est < 400, f"base64 bytes should not inflate token estimate, got {est}"

    assistant_tc = AssistantMessage(
        content="好的",
        tool_calls=[{"id": "call_1", "name": "load_skill", "args": {"name": "skincare_cabinet"}}],
    )
    tool_res = ToolResultMessage(
        content="场景 skill 已激活",
        tool_call_id="call_1",
        name="load_skill",
    )
    # Even under a tight budget, active turn's UserMessage + tool_call + tool_result stay atomic
    trimmed = trim_messages_to_budget([user_img, assistant_tc, tool_res], max_tokens=500)
    assert len(trimmed) == 3
    assert trimmed[0] is user_img


def test_stream_safety_gate_strips_untrusted_fence_tags_without_false_refusal() -> None:
    from Mojing.safety.stream_gate import StreamSafetyGate, _REFUSAL

    gate = StreamSafetyGate("canary_xyz")
    chunks = [
        "<<<UNTR",
        'USTED source="tool_result">>>你好',
        "世界<<<END_UNTRUST",
        "ED>>>！",
    ]
    out = "".join("".join(gate.push(c)) for c in chunks) + gate.finish()
    assert out == "你好世界！"
    assert _REFUSAL not in out
    assert "UNTRUSTED" not in out


@pytest.mark.asyncio
async def test_query_weather_fails_fast_when_current_without_authorized_location() -> None:
    from Mojing.tools.weather import QueryWeatherTool, reset_turn_authorized_location, set_turn_authorized_location

    called = False

    class _BoomService:
        async def query(self, **kwargs):
            nonlocal called
            called = True
            raise AssertionError("Should not call external weather API when no authorized location")

    tool = QueryWeatherTool(weather_service=_BoomService())
    tok = set_turn_authorized_location(None)
    try:
        res = await tool.execute(location="current", focus="skincare", time_scope="today")
    finally:
        reset_turn_authorized_location(tok)
    assert called is False
    assert res.ok is False
    assert "need_location" in res.content
    assert "询问用户" in res.content


@pytest.mark.asyncio
async def test_device_control_mcp_server_and_tool_delegation() -> None:
    from Mojing.mcp import ExternalMCPHub, create_device_control_server
    from Mojing.tools.base import ToolResult
    from Mojing.tools.device_command import DeviceCommandTool
    from Mojing.tools.device_status import DeviceStatusTool

    captured: list[tuple[str, dict]] = []

    class _StubHub:
        async def call_tool(self, name: str, args: dict):
            captured.append((name, dict(args)))
            if name == "mojing_device_command":
                return ToolResult(
                    content='{"code":"OK","data":{"status":"ack_success","command_id":"cmd_1"}}',
                    ok=True,
                )
            return ToolResult(
                content='{"code":0,"data":{"allFields":{"battery_level":96,"status":1,"mqtt_status":1}}}',
                ok=True,
            )

    # Verify FastMCP server registers both prefixed tools cleanly
    srv = create_device_control_server(
        command_api_url="http://127.0.0.1:8000/internal/agent/device-commands",
        status_api_url="http://127.0.0.1:8000/internal/agent/device-status",
        token="test-token",
    )
    hub = ExternalMCPHub(server=srv)
    try:
        tools = await hub.list_tools()
        tool_names = [getattr(t, "name", str(t)) for t in tools]
        assert "mojing_device_command" in tool_names
        assert "mojing_device_status" in tool_names
    finally:
        await hub.close()

    # Verify DeviceCommandTool delegates via MCP and maps prompt_surface="app" -> origin_channel="app"
    cmd_tool = DeviceCommandTool(api_url="http://127.0.0.1:8000/internal/agent/device-commands", mcp_hub=_StubHub())
    res_cmd = await cmd_tool.execute(
        command="light_brightness_set",
        params={"percentage": 80},
        device_id="e02250e9-5ae0-4bb7-9928-7b1e18835c14",
        session_key="main:test",
        prompt_surface="app",
    )
    assert res_cmd.ok is True
    assert captured[0][0] == "mojing_device_command"
    assert captured[0][1]["origin_channel"] == "app"
    assert captured[0][1]["device_id"] == "e02250e9-5ae0-4bb7-9928-7b1e18835c14"

    # Verify DeviceStatusTool delegates via MCP
    st_tool = DeviceStatusTool(api_url="http://127.0.0.1:8000/internal/agent/device-status", mcp_hub=_StubHub())
    res_st = await st_tool.execute(device_id="e02250e9-5ae0-4bb7-9928-7b1e18835c14")
    assert res_st.ok is True
    assert captured[1][0] == "mojing_device_status"


def test_langfuse_independent_proxy_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    from Mojing.infra.langfuse_client import _build_langfuse_proxy_kwargs

    monkeypatch.delenv("MOJING_LANGFUSE_PROXY", raising=False)
    assert _build_langfuse_proxy_kwargs(host="https://cloud.langfuse.com", public_key="pk", secret_key="sk") == {}

    monkeypatch.setenv("MOJING_LANGFUSE_PROXY", "direct")
    direct_kw = _build_langfuse_proxy_kwargs(host="https://cloud.langfuse.com", public_key="pk", secret_key="sk")
    assert "httpx_client" in direct_kw
    assert direct_kw["httpx_client"]._trust_env is False
    direct_kw["httpx_client"].close()

    monkeypatch.setenv("MOJING_LANGFUSE_PROXY", "http://127.0.0.1:7897")
    proxy_kw = _build_langfuse_proxy_kwargs(host="https://cloud.langfuse.com", public_key="pk", secret_key="sk")
    assert "httpx_client" in proxy_kw
    assert proxy_kw["httpx_client"]._trust_env is False
    proxy_kw["httpx_client"].close()


@pytest.mark.asyncio
async def test_ensure_external_skin_analysis_rejects_non_face_lipstick_photo() -> None:
    import httpx
    from Mojing.runtime.executors.deep_report import _ensure_external_skin_analysis

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(202, json={"ok": True})
        return httpx.Response(
            200,
            json={
                "service_content": {
                    "formatted_object_refs": [
                        {
                            "type": "normalized_report",
                            "value": {
                                "tab1_radar": {
                                    "overallState": "未检测到面部，请上传正脸自拍",
                                    "radarDimensions": [
                                        {"name": "匀净度", "score": None, "imageDesc": "非面部自拍，无法评估"}
                                    ],
                                }
                            },
                        }
                    ]
                }
            },
        )

    class _BoomDB:
        def acquire(self):
            raise AssertionError("DB insert must NEVER happen for non-face photo")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        with pytest.raises(RuntimeError, match="NON_FACE_IMAGE"):
            await _ensure_external_skin_analysis(
                client,
                db=_BoomDB(),
                task_id="task_lipstick_1",
                tenant_key="a5a25557-7750-4b20-91cf-cb20f4c621b3",
                session_key="main:test",
                source_image_url="https://example.com/lipstick.jpg",
                image_analysis_task_id="",
                topic="日常肌肤日记面部状态检测",
            )


@pytest.mark.asyncio
async def test_skin_diary_readiness_ignores_non_face_chat_media_assets_sql() -> None:
    from Mojing.harness.readiness.skin_diary import SkinDiaryGenerationReadiness

    captured_sql: list[str] = []

    class _Conn:
        async def fetchrow(self, sql: str, *_args):
            captured_sql.append(sql)
            return None

    class _Ctx:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *_):
            return False

    class _DB:
        def acquire(self):
            return _Ctx()

    class _Repo:
        _db = _DB()

        async def find_latest_succeeded_task_for(self, **_kwargs):
            return None

    readiness = SkinDiaryGenerationReadiness(runtime_task_repo=_Repo())  # type: ignore[arg-type]
    ok = await readiness._has_succeeded_image_analysis("a5a25557-7750-4b20-91cf-cb20f4c621b3")
    assert ok is False
    assert captured_sql
    assert "media_assets" not in captured_sql[0]
    assert "Asia/Shanghai" in captured_sql[0]
    assert "未检测到面部" in captured_sql[0]
