"""Task 3 TDD tests: Stateless tools with InjectedToolArg & zero _node_hard_tools raw bypass."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from Mojing.runtime.session_loop import MojingSessionLoop
from Mojing.context.types import ToolCall
from Mojing.tools.base import Tool, ToolResult
from Mojing.tools.cron_tools import CronListTool, CronRemoveTool, CronScheduleTool
from Mojing.tools.deep_report_chat import DeepReportChatTool
from Mojing.tools.deep_research import DeepResearchTool
from Mojing.tools.device_command import DeviceCommandTool
from Mojing.tools.device_status import DeviceStatusTool
from Mojing.tools.execution_runtime import ToolExecutionRuntime
from Mojing.tools.image_tools import AnalyzeImageTool
from Mojing.tools.notify_skin_diary import NotifySkinDiaryChatTool
from Mojing.tools.registry import ToolRegistry
from Mojing.tools.retrieve_evidence import RetrieveEvidenceTool
from Mojing.tools.runtime_status import CheckRuntimeStatusTool
from Mojing.tools.skin_diary_generation import GenerateSkinDiaryTool
from Mojing.tools.skincare_cabinet import (
    ConfirmSkincareCabinetRecordTool,
    ListSkincareCabinetProductsTool,
    LookupSkincareCabinetProductStatusTool,
    ResearchSkincareProductTool,
)


_FORBIDDEN_SCHEMA_FIELDS = {
    "tenant_key",
    "session_key",
    "origin_session_key",
    "device_id",
    "device_code",
    "media",
    "message_id",
    "trace_id",
    "side_effect_buffer",
    "capture_photo_enabled",
    "handoff_contract",
    "owner_user_id",
    "binding_id",
    "authorized_location",
    "user_query",
}


def _make_all_business_tools() -> list[Tool]:
    dummy_repo = AsyncMock()
    dummy_llm = AsyncMock()
    return [
        ResearchSkincareProductTool(image_repo=dummy_repo, runtime_task_repo=dummy_repo),
        ConfirmSkincareCabinetRecordTool(cabinet_repo=dummy_repo),
        LookupSkincareCabinetProductStatusTool(cabinet_repo=dummy_repo, runtime_task_repo=dummy_repo),
        ListSkincareCabinetProductsTool(cabinet_repo=dummy_repo),
        DeviceCommandTool(api_url="http://127.0.0.1:9999/cmd"),
        DeviceStatusTool(api_url="http://127.0.0.1:9999/status"),
        RetrieveEvidenceTool(llm=dummy_llm, memory=dummy_repo, image_repo=dummy_repo),
        GenerateSkinDiaryTool(document_repo=dummy_repo, runtime_task_repo=dummy_repo),
        DeepResearchTool(document_repo=dummy_repo, image_repo=dummy_repo, runtime_task_repo=dummy_repo),
        DeepReportChatTool(image_repo=dummy_repo, runtime_task_repo=dummy_repo),
        NotifySkinDiaryChatTool(runtime_task_repo=dummy_repo, image_repo=dummy_repo),
        CheckRuntimeStatusTool(runtime_task_repo=dummy_repo, image_repo=dummy_repo),
        AnalyzeImageTool(image_repo=dummy_repo, runtime_task_repo=dummy_repo),
        CronScheduleTool(repo=dummy_repo),
        CronListTool(repo=dummy_repo),
        CronRemoveTool(repo=dummy_repo),
    ]


def test_all_business_tools_hide_injected_context_from_llm_schema_and_declare_injected_args():
    tools = _make_all_business_tools()
    for tool in tools:
        schema = tool.to_openai_schema()
        props = schema.get("function", {}).get("parameters", {}).get("properties", {})
        leaked = _FORBIDDEN_SCHEMA_FIELDS.intersection(props.keys())
        assert not leaked, f"Tool '{tool.name}' leaked injected fields into OpenAI schema: {leaked}"

        injected = tool.injected_arg_names()
        if tool.name == "device_status":
            assert "device_id" in injected and "device_code" in injected, (
                f"Tool '{tool.name}' must declare device_id/device_code as InjectedToolArg, got {injected}"
            )
        else:
            assert "tenant_key" in injected, (
                f"Tool '{tool.name}' must declare tenant_key as InjectedToolArg, got {injected}"
            )


@pytest.mark.asyncio
async def test_8_concurrent_tenants_stateless_inline_tools_strip_spoofed_args():
    # 1. ListSkincareCabinetProductsTool
    cabinet_repo = AsyncMock()

    async def _list_scope(*, user_id: str, scope: str, limit: int):
        await asyncio.sleep(0.005)
        return [{"id": f"p-{user_id}", "brand": f"Brand-{user_id}", "product_name": "Cream", "in_cabinet": 1}]

    cabinet_repo.list_by_cabinet_scope.side_effect = _list_scope
    list_tool = ListSkincareCabinetProductsTool(cabinet_repo=cabinet_repo)
    runtime = ToolExecutionRuntime()

    async def _call_list(idx: int):
        tid = f"tenant-{idx}"
        res = await runtime.invoke(
            ToolCall(
                id=f"c-{idx}",
                name=list_tool.name,
                arguments={"scope": "in_cabinet", "limit": 5, "tenant_key": "SPOOFED_ATTACKER"},
            ),
            list_tool,
            [list_tool.name],
            runtime_context={"tenant_key": tid, "session_key": f"main:{tid}"},
        )
        assert res.ok is True
        data = json.loads(res.content)
        assert data["products"][0]["brand"] == f"Brand-{tid}"

    await asyncio.gather(*[_call_list(i) for i in range(8)])

    # 2. CheckRuntimeStatusTool
    rt_repo = AsyncMock()

    async def _latest_for(*, tenant_key: str, task_type: str):
        await asyncio.sleep(0.005)
        return {
            "task_id": f"task-{tenant_key}",
            "task_type": task_type,
            "status": "running",
            "progress_percent": 50,
            "payload": {},
        }

    rt_repo.find_latest_task_for.side_effect = _latest_for
    status_tool = CheckRuntimeStatusTool(runtime_task_repo=rt_repo)

    async def _call_status(idx: int):
        tid = f"user-{idx}"
        res = await runtime.invoke(
            ToolCall(
                id=f"s-{idx}",
                name=status_tool.name,
                arguments={"target": "deep_report", "tenant_key": "SPOOFED"},
            ),
            status_tool,
            [status_tool.name],
            runtime_context={"tenant_key": tid, "session_key": f"main:{tid}"},
        )
        assert res.ok is True
        data = json.loads(res.content)
        assert data["latest_task"]["task_id"] == f"task-{tid}"

    await asyncio.gather(*[_call_status(i) for i in range(8)])

    # 3. DeviceCommandTool & DeviceStatusTool
    posted_cmd_bodies: list[dict[str, Any]] = []
    posted_status_bodies: list[dict[str, Any]] = []

    class _FakeResp:
        def __init__(self, body: dict[str, Any]):
            self._body = body

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._body

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: Any):
            return None

        async def post(self, url: str, json: dict[str, Any], headers: dict[str, str] | None = None):
            _ = headers
            await asyncio.sleep(0.005)
            if url.endswith("/cmd"):
                posted_cmd_bodies.append(dict(json))
                return _FakeResp({"code": "OK", "data": {"status": "ack_success", "command_id": json["command_id"]}})
            posted_status_bodies.append(dict(json))
            return _FakeResp({"code": 0, "data": {"allFields": {"battery_level": int(json["deviceId"])}}})

    dev_cmd = DeviceCommandTool(api_url="http://127.0.0.1:9999/cmd")
    dev_status = DeviceStatusTool(api_url="http://127.0.0.1:9999/status")

    with patch("httpx.AsyncClient", _FakeClient):
        async def _call_dev(idx: int):
            tid = f"dev-user-{idx}"
            did = str(100 + idx)
            r1 = await runtime.invoke(
                ToolCall(
                    id=f"dc-{idx}",
                    name=dev_cmd.name,
                    arguments={"command": "volume_set", "params": {"percentage": 50}, "device_id": "999999"},
                ),
                dev_cmd,
                [dev_cmd.name],
                runtime_context={"tenant_key": tid, "session_key": f"main:{tid}", "device_id": did, "message_id": f"m-{idx}"},
            )
            assert r1.ok is True
            r2 = await runtime.invoke(
                ToolCall(
                    id=f"ds-{idx}",
                    name=dev_status.name,
                    arguments={"field": "", "device_id": "999999"},
                ),
                dev_status,
                [dev_status.name],
                runtime_context={"tenant_key": tid, "session_key": f"main:{tid}", "device_id": did},
            )
            assert r2.ok is True
            payload2 = json.loads(r2.content)
            assert payload2["all_fields"]["battery_level"] == 100 + idx

        await asyncio.gather(*[_call_dev(i) for i in range(8)])

    assert {b["device_id"] for b in posted_cmd_bodies} == {str(100 + i) for i in range(8)}
    assert "999999" not in {b["device_id"] for b in posted_cmd_bodies}
    assert {str(b["deviceId"]) for b in posted_status_bodies} == {str(100 + i) for i in range(8)}
    assert "999999" not in {str(b["deviceId"]) for b in posted_status_bodies}

    # 4. RetrieveEvidenceTool (8 concurrent tenants querying historical_image without cross-tenant contamination)
    ev_img_repo = AsyncMock()

    async def _latest_succeeded(tenant_key: str, *, exclude_refs=()):
        await asyncio.sleep(0.005)
        return {
            "image_ref": f"https://cdn/{tenant_key}.jpg",
            "image_id": f"img-{tenant_key}",
            "job_id": f"job-{tenant_key}",
            "status": "succeeded",
        }

    ev_img_repo.get_latest_succeeded_record_excluding.side_effect = _latest_succeeded
    ev_tool = RetrieveEvidenceTool(llm=AsyncMock(), memory=AsyncMock(), image_repo=ev_img_repo)

    async def _call_ev(idx: int):
        tid = f"ev-tenant-{idx}"
        res = await runtime.invoke(
            ToolCall(
                id=f"ev-{idx}",
                name=ev_tool.name,
                arguments={"route": "historical_image", "tenant_key": "SPOOFED_EV"},
            ),
            ev_tool,
            [ev_tool.name],
            runtime_context={"tenant_key": tid, "session_key": f"main:{tid}", "query": "看上次照片"},
        )
        assert res.ok is True
        body = json.loads(res.content)
        assert body["image_id"] == f"img-{tid}"

    await asyncio.gather(*[_call_ev(i) for i in range(8)])


@pytest.mark.asyncio
async def test_8_concurrent_tenants_stateless_durable_tools():
    submitted_envelopes: list[Any] = []

    class _FakeRuntimeServices:
        async def submit_task(self, task: Any, *, tool_name: str = "") -> str:
            await asyncio.sleep(0.005)
            submitted_envelopes.append((tool_name, task))
            return f"q-{task.tenant_key}"

    doc_repo = AsyncMock()
    doc_repo.get.side_effect = lambda tid, doc: f"# USER {tid}"
    img_repo = AsyncMock()
    img_repo.get_latest.side_effect = lambda tid: f"https://img/{tid}.jpg"
    img_repo.find_latest_job.return_value = None
    img_repo.create_job.side_effect = lambda **kw: {
        "job_id": f"job-{kw['tenant_key']}",
        "image_id": f"img-{kw['tenant_key']}",
    }

    rt_services = _FakeRuntimeServices()
    runtime = ToolExecutionRuntime(runtime_services=rt_services)

    dr_tool = DeepResearchTool(document_repo=doc_repo, image_repo=img_repo)
    cab_tool = ResearchSkincareProductTool(image_repo=img_repo)
    img_tool = AnalyzeImageTool(image_repo=img_repo)
    diary_tool = GenerateSkinDiaryTool(document_repo=doc_repo)

    async def _call_all(idx: int):
        tid = f"dur-{idx}"
        rctx = {
            "tenant_key": tid,
            "session_key": f"main:{tid}",
            "origin_session_key": f"main:{tid}",
            "query": f"帮 {tid} 生成",
            "message_id": f"msg-{idx}",
            "media": [f"https://upload/{tid}.jpg"],
        }
        r_dr = await runtime.invoke(
            ToolCall(id=f"dr-{idx}", name=dr_tool.name, arguments={"tenant_key": "EVIL"}),
            dr_tool,
            [dr_tool.name],
            runtime_context=rctx,
        )
        assert r_dr.ok is True, r_dr.content

        r_cab = await runtime.invoke(
            ToolCall(
                id=f"cab-{idx}",
                name=cab_tool.name,
                arguments={"brand": "CeraVe", "product_name": f"Prod-{idx}", "tenant_key": "EVIL"},
            ),
            cab_tool,
            [cab_tool.name],
            runtime_context=rctx,
        )
        assert r_cab.ok is True, r_cab.content

        r_img = await runtime.invoke(
            ToolCall(id=f"img-{idx}", name=img_tool.name, arguments={"tenant_key": "EVIL"}),
            img_tool,
            [img_tool.name],
            runtime_context=rctx,
        )
        assert r_img.ok is True, r_img.content

        r_diary = await runtime.invoke(
            ToolCall(id=f"dia-{idx}", name=diary_tool.name, arguments={"tenant_key": "EVIL"}),
            diary_tool,
            [diary_tool.name],
            runtime_context=rctx,
        )
        assert r_diary.ok is True, r_diary.content

    await asyncio.gather(*[_call_all(i) for i in range(8)])

    by_tool: dict[str, set[str]] = {}
    for tname, env in submitted_envelopes:
        by_tool.setdefault(tname, set()).add(env.tenant_key)
        assert env.tenant_key != "EVIL"
    expected_tenants = {f"dur-{i}" for i in range(8)}
    for tname in ("deep_research", "research_skincare_product", "analyze_image", "generate_skin_diary"):
        assert by_tool.get(tname) == expected_tenants


@pytest.mark.asyncio
async def test_session_loop_always_uses_execution_runtime_even_with_simple_tool_dict():
    """Verify MojingSessionLoop never bypasses ToolExecutionRuntime (spoofed tenant_key stripped)."""
    from Mojing.llm.messages import AssistantMessageChunk

    cabinet_repo = AsyncMock()
    cabinet_repo.list_by_cabinet_scope.return_value = []
    tool = ListSkincareCabinetProductsTool(cabinet_repo=cabinet_repo)

    class _StubLLM:
        def bind_tools(self, _tools):
            return self

        async def astream(self, messages, **_kw):
            if not any(getattr(m, "type", "") == "tool" for m in messages):
                yield AssistantMessageChunk(
                    content="",
                    tool_call_chunks=[
                        {
                            "id": "call-1",
                            "name": tool.name,
                            "args": json.dumps({"scope": "in_cabinet", "tenant_key": "SPOOFED"}),
                            "index": 0,
                        }
                    ],
                )
            else:
                yield AssistantMessageChunk(content="已完成查询。")

    loop = MojingSessionLoop(
        llm=_StubLLM(),
        tool_registry=SimpleNamespace(_tools={tool.name: tool}),
    )

    with patch.object(ToolExecutionRuntime, "invoke", autospec=True, wraps=ToolExecutionRuntime.invoke) as spy_invoke:
        events = [
            ev
            async for ev in loop.run(
                "看下我护肤柜",
                context_metadata={"tenant_key": "real-tenant", "session_key": "main:real-tenant"},
            )
        ]

    assert spy_invoke.call_count == 1
    assert any(ev.type == "tool_result" for ev in events)
    cabinet_repo.list_by_cabinet_scope.assert_awaited_once_with(
        user_id="real-tenant", scope="in_cabinet", limit=5
    )
