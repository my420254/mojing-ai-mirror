"""Ticket 07 TDD: ReAct 真并行、5 道护栏与第 7 步体面收尾、trim_messages、天气熔断器。"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from types import SimpleNamespace
from unittest.mock import AsyncMock

from Mojing.llm.messages import (
    AssistantMessage,
    AssistantMessageChunk,
    ToolResultMessage,
    UserMessage,
)
from Mojing.tools.base import Tool, ToolResult


class _SlowReadTool(Tool):
    read_only = True

    def __init__(self, tool_name: str, delay_s: float = 0.05) -> None:
        self.name = tool_name
        self.description = f"slow read tool {tool_name}"
        self._delay_s = delay_s
        self.calls = 0

    async def execute(self, **kwargs: Any) -> ToolResult:
        self.calls += 1
        await asyncio.sleep(self._delay_s)
        return ToolResult(
            ok=True,
            content=json.dumps({"ok": True, "tool": self.name, "args": kwargs}),
        )


def test_g_loop_01_parallel_readonly_tools_including_retrieve_evidence() -> None:
    from Mojing.runtime.session_loop import MojingSessionLoop

    t_ev = _SlowReadTool("retrieve_evidence", 0.08)
    t_w = _SlowReadTool("query_weather", 0.08)
    t_cab = _SlowReadTool("list_skincare_cabinet_products", 0.08)

    assert t_ev.concurrency_safe_for({}) is True

    class _FakeLLM:
        def __init__(self) -> None:
            self.step = 0

        async def stream_with_retry(self, messages: Any, tools: Any = None):
            del messages, tools
            self.step += 1
            if self.step == 1:
                yield AssistantMessageChunk(
                    content="",
                    tool_calls=[
                        {"id": "c1", "name": "retrieve_evidence", "args": {"query": "泛红"}},
                        {"id": "c2", "name": "query_weather", "args": {"location": "上海"}},
                        {"id": "c3", "name": "list_skincare_cabinet_products", "args": {"scope": "in_cabinet"}},
                    ],
                )
                return
            yield AssistantMessageChunk(content="已完成综合分析。")

    loop = MojingSessionLoop(_FakeLLM(), SimpleNamespace(tools={t.name: t for t in (t_ev, t_w, t_cab)}))

    async def _run():
        t0 = time.perf_counter()
        events = [ev async for ev in loop.run("查一下天气、护肤柜和皮肤档案")]
        return events, time.perf_counter() - t0

    events, elapsed = asyncio.run(_run())
    assert elapsed < 0.19, f"expected parallel execution < 0.19s (vs >=0.24s serial), got {elapsed:.3f}s"
    assert any(ev.type == "done" for ev in events)
    assert t_ev.calls == 1 and t_w.calls == 1 and t_cab.calls == 1


def test_g_loop_01_per_tool_cap_2_and_step_7_graceful_closing() -> None:
    from Mojing.runtime.session_loop import MojingSessionLoop

    t_w = _SlowReadTool("query_weather", 0.005)
    t_kb = _SlowReadTool("search_skincare_knowledge", 0.005)
    seen_tools_per_step: list[Any] = []

    class _LoopingLLM:
        def __init__(self) -> None:
            self.step = 0

        async def stream_with_retry(self, messages: Any, tools: Any = None):
            del messages
            seen_tools_per_step.append(tools)
            self.step += 1
            if self.step <= 3:
                yield AssistantMessageChunk(
                    content="",
                    tool_calls=[
                        {"id": f"w_{self.step}", "name": "query_weather", "args": {"location": f"上海{self.step}"}},
                    ],
                )
                return
            if self.step <= 6:
                yield AssistantMessageChunk(
                    content="",
                    tool_calls=[
                        {"id": f"k_{self.step}", "name": "search_skincare_knowledge", "args": {"query": f"泛红{self.step}"}},
                    ],
                )
                return
            assert tools is None, f"step 7 must strip all tools, got {tools}"
            yield AssistantMessageChunk(content="综合以上信息，建议温和保湿修护。")

    loop = MojingSessionLoop(_LoopingLLM(), SimpleNamespace(tools={t.name: t for t in (t_w, t_kb)}), max_iterations=7)

    async def _run():
        return [ev async for ev in loop.run("帮我反复查一下")]

    events = asyncio.run(_run())
    # query_weather called 3 times -> 3rd call intercepted (actual executions <= 2)
    assert t_w.calls == 2, f"expected query_weather capped at 2 calls, got {t_w.calls}"
    assert any(
        ev.type == "tool_result" and "tool_per_turn_cap_exceeded" in ev.result
        for ev in events
    )
    # Step 7 strips tools and finishes gracefully with DoneEvent (no ErrorEvent!)
    assert not any(ev.type == "error" for ev in events)
    assert any(ev.type == "done" and "温和保湿" in ev.result for ev in events)


def test_g_loop_01_trim_messages_preserves_tool_pairs_via_langchain() -> None:
    from Mojing.context.assembler import trim_messages_to_budget

    msgs = [
        UserMessage(content="第一轮问题" * 20),
        AssistantMessage(content="", tool_calls=[{"id": "c1", "name": "t1", "args": {}}]),
        ToolResultMessage(content="结果1" * 20, tool_call_id="c1", name="t1"),
        AssistantMessage(content="第一轮回答" * 20),
        UserMessage(content="第二轮最新问题"),
        AssistantMessage(content="", tool_calls=[{"id": "c2", "name": "t2", "args": {}}]),
        ToolResultMessage(content="最新结果", tool_call_id="c2", name="t2"),
    ]
    trimmed = trim_messages_to_budget(msgs, max_tokens=160)
    assert not isinstance(trimmed[0], ToolResultMessage), "orphan ToolResultMessage at start"
    assert any(isinstance(m, UserMessage) and "第二轮最新问题" in str(m.content) for m in trimmed)


def test_g_loop_02_weather_circuit_breaker_opens_on_consecutive_failures() -> None:
    from Mojing.services.weather import VolcengineWeatherSearchService

    svc = VolcengineWeatherSearchService(api_url="", api_key="")
    calls = 0

    async def _failing_query(**kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"ok": False, "error": "weather_unavailable", "summary": "timeout"}

    svc._query_uncached = _failing_query  # type: ignore[method-assign]

    for _ in range(3):
        res = asyncio.run(svc.query(location="上海"))
        assert res["ok"] is False

    # 4th call should be short-circuited by CircuitBreaker without calling _query_uncached
    res4 = asyncio.run(svc.query(location="上海"))
    assert res4["ok"] is False
    assert res4.get("error_code") == "weather_circuit_open" or "维护中" in str(res4.get("error") or "")
    assert calls == 3
