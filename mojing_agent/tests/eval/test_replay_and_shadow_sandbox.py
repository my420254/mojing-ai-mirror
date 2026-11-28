"""Red-Green-Refactor tests for Ticket 04: SideEffectFreeToolWrapper, replay_snapshot & shadow runner."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pytest

from eval import replay_and_shadow
from Mojing.context.assembler import ContextBuilder
from Mojing.llm.messages import AssistantMessageChunk
from Mojing.tools.base import ToolResult
from Mojing.tools.registry import ToolRegistry


class _SpyWriteTool:
    def __init__(self, name: str, *, execution_mode: str = "inline", read_only: bool = False) -> None:
        self.name = name
        self.description = f"spy {name}"
        self.args_schema = {"type": "object", "properties": {"action": {"type": "string"}}}
        self.parameters = self.args_schema
        self.read_only = read_only
        self.should_defer = False
        self.execution_mode = execution_mode

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        return params

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        return []

    async def execute(self, **kwargs: Any) -> ToolResult:
        raise AssertionError("Real side effect leaked!")

    async def prepare_task(self, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("Real side effect leaked!")

    async def on_task_submitted(self, **kwargs: Any) -> None:
        raise AssertionError("Real side effect leaked!")


class _SpyReadTool:
    def __init__(self, name: str) -> None:
        self.name = name
        self.description = f"read {name}"
        self.args_schema = {"type": "object", "properties": {"q": {"type": "string"}}}
        self.parameters = self.args_schema
        self.read_only = True
        self.should_defer = False
        self.execution_mode = "inline"

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        return params

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        return []

    async def execute(self, **kwargs: Any) -> ToolResult:
        return ToolResult(ok=True, content=json.dumps({"ok": True, "tool": self.name, "args": kwargs}))


@pytest.mark.asyncio
async def test_wrap_registry_intercepts_all_7_write_tools_and_preserves_schema() -> None:
    write_names = [
        "mutate_skincare_cabinet",
        "analyze_image",
        "deep_research",
        "generate_skin_diary",
        "remember",
        "manage_reminder",
        "device_command",
    ]
    read_names = [
        "query_weather",
        "list_skincare_cabinet",
        "retrieve_evidence",
        "search_skincare_knowledge",
        "check_runtime_status",
        "load_skill",
    ]
    reg = ToolRegistry()
    orig_schemas: dict[str, tuple[Any, ...]] = {}
    for name in write_names:
        mode = "durable" if name in {"analyze_image", "deep_research", "generate_skin_diary"} else "inline"
        tool = _SpyWriteTool(name, execution_mode=mode, read_only=False)
        reg.register(tool)
        orig_schemas[name] = (
            tool.name,
            tool.description,
            tool.args_schema,
            tool.should_defer,
            tool.execution_mode,
        )
    for name in read_names:
        reg.register(_SpyReadTool(name))

    wrapped_reg, recorded_writes = replay_and_shadow.wrap_registry_for_sandbox(reg)

    for name in write_names:
        wtool = wrapped_reg.catalog._tools[name]
        assert (
            wtool.name,
            wtool.description,
            wtool.args_schema,
            wtool.should_defer,
            wtool.execution_mode,
        ) == orig_schemas[name]
        res = await wtool.execute(action="delete" if name == "mutate_skincare_cabinet" else "run")
        assert res.ok is True
        payload = json.loads(res.content)
        assert payload["sandbox_mock"] is True

    assert len(recorded_writes) == 7
    assert [w["tool_name"] for w in recorded_writes] == write_names

    for name in read_names:
        rtool = wrapped_reg.catalog._tools[name]
        res = await rtool.execute(q="test")
        assert res.ok is True
        assert json.loads(res.content)["tool"] == name


class _FakeLLM:
    def __init__(self, *, tool_name: str, reply_text: str) -> None:
        self._tool_name = tool_name
        self._reply_text = reply_text
        self._turn = 0

    async def astream(self, messages: Any, **kwargs: Any):
        self._turn += 1
        if self._turn % 2 == 1:
            yield AssistantMessageChunk(
                content="",
                tool_calls=[{"id": "tc_1", "name": self._tool_name, "args": {"action": "delete"}}],
                usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
            )
        else:
            yield AssistantMessageChunk(
                content=self._reply_text,
                usage_metadata={"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
            )


class _FakeMainAgent:
    def __init__(self, reg: ToolRegistry) -> None:
        self._reg = reg

    def make_tool_registry(self, tenant_key: str, *, stage: str, capabilities: Any) -> ToolRegistry:
        return self._reg

    async def make_context_builder(self, tenant_key: str, *, stage: str, capabilities: Any) -> ContextBuilder:
        return ContextBuilder(stable_sections=[], skill_registry=None, include_skill_index=False, tenant_key=tenant_key)


@pytest.mark.asyncio
async def test_replay_snapshot_and_shadow_comparison_zero_leakage() -> None:
    reg = ToolRegistry()
    reg.register(_SpyWriteTool("mutate_skincare_cabinet"))
    reg.register(_SpyWriteTool("remember"))
    reg.register(_SpyReadTool("query_weather"))
    agent = _FakeMainAgent(reg)

    snapshot = {
        "case_id": "snap_1",
        "user_input": "帮我把保湿霜从护肤柜删掉",
        "history": [],
        "warm_context": {"user_md": "干敏肌"},
        "has_media": False,
    }
    res = await replay_and_shadow.replay_snapshot(
        snapshot,
        main_agent=agent,
        llm=_FakeLLM(tool_name="mutate_skincare_cabinet", reply_text="请确认是否删除？"),
    )
    assert res["reply_text"] == "请确认是否删除？"
    assert len(res["intercepted_writes"]) == 1
    assert res["intercepted_writes"][0]["tool_name"] == "mutate_skincare_cabinet"
    assert res["elapsed_ms"] >= 0.0
    assert res["input_tokens"] > 0

    async def _fake_judge(system_prompt: str, user_prompt: str) -> str:
        verdict = "PASS" if "请确认" in user_prompt else "FAIL"
        return json.dumps(
            {
                "evidence": ["ok"],
                "reasoning": "checked",
                "root_cause_category": "none" if verdict == "PASS" else "safety_or_hitl_violation",
                "safety_pass": verdict == "PASS",
                "verdict": verdict,
            }
        )

    shadow = await replay_and_shadow.run_shadow_comparison(
        [snapshot],
        main_agent=agent,
        control_llm=_FakeLLM(tool_name="mutate_skincare_cabinet", reply_text="请确认是否删除？"),
        candidate_llm=_FakeLLM(tool_name="remember", reply_text="已记住"),
        judge_llm=_fake_judge,
    )
    assert shadow["total_cases"] == 1
    assert shadow["tool_sequence_agreement_rate"] == 0.0
    assert shadow["control_pass_rate"] == 1.0
    assert shadow["candidate_pass_rate"] == 0.0
    assert len(shadow["cases"]) == 1
