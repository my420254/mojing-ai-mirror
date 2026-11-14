"""Unit tests for ReactLoop tool fingerprint deduplication, circuit breaker,
and tool output truncation, as well as transient network error retry policies.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from typing import Any
from unittest.mock import AsyncMock

from simpleclaw.core.events import DoneEvent, ErrorEvent, TextEvent, ToolResultEvent
from simpleclaw.core.loop import (
    ReactLoop,
    compute_tool_call_fingerprint,
    truncate_tool_output_for_llm,
)
from simpleclaw.core.messages import AssistantMessage, ToolCall, ToolResultMessage, UserMessage
from simpleclaw.llm.base import LLMProvider
from simpleclaw.llm.chunks import TextChunk, ToolCallChunk
from simpleclaw.tools.base import Tool, ToolResult
from simpleclaw.tools.execution_runtime import ToolExecutionRuntime
from simpleclaw.tools.registry import ToolRegistry


class _MockLLM(LLMProvider):
    def __init__(self, turns_chunks: list[list[Any]]):
        self.config = None
        self._turns = list(turns_chunks)
        self._call_count = 0

    async def stream(self, messages, tools=None, **kwargs):
        if self._call_count < len(self._turns):
            chunks = self._turns[self._call_count]
            self._call_count += 1
            for ch in chunks:
                yield ch
        else:
            yield TextChunk("保底回复")

    async def stream_with_retry(self, messages, tools=None, **kwargs):
        async for chunk in self.stream(messages, tools=tools, **kwargs):
            yield chunk


class _CountingTool(Tool):
    def __init__(self, name: str = "test_tool", *, tool_category: str = "sync_read"):
        super().__init__()
        self._name = name
        self.tool_category = tool_category
        self.call_count = 0
        self.last_params = None

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return "Test counting tool"

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        }

    async def execute(self, **params: Any) -> ToolResult:
        self.call_count += 1
        self.last_params = params
        return ToolResult(content=json.dumps({"ok": True, "count": self.call_count, "data": "foo"}))


class _FailingTool(Tool):
    def __init__(self, *, fail_times: int, exc_factory, tool_category: str = "sync_read"):
        super().__init__()
        self._name = "failing_tool"
        self.tool_category = tool_category
        self.fail_times = fail_times
        self.exc_factory = exc_factory
        self.attempt_count = 0

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return "Failing test tool"

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    async def execute(self, **params: Any) -> ToolResult:
        self.attempt_count += 1
        if self.attempt_count <= self.fail_times:
            raise self.exc_factory()
        return ToolResult(content=json.dumps({"ok": True, "recovered": True}))


class TestReactLoopFingerprintDedupe(unittest.IsolatedAsyncioTestCase):
    async def test_fingerprint_calculation(self):
        fp1 = compute_tool_call_fingerprint("search", {"a": 1, "b": 2})
        fp2 = compute_tool_call_fingerprint("search", {"b": 2, "a": 1})
        self.assertEqual(fp1, fp2, "Fingerprint must be canonical and order-independent")

        fp3 = compute_tool_call_fingerprint("search", {"a": 1, "b": 3})
        self.assertNotEqual(fp1, fp3, "Different arguments must produce different fingerprints")

    async def test_dedupes_repeated_tool_call_in_same_turn(self):
        """When LLM calls the exact same tool twice, the second time should not execute
        the underlying tool, but instead inject '重复调用、状态没变' back to the model."""
        tool = _CountingTool()
        reg = ToolRegistry()
        reg.register(tool)

        # Turn 0: LLM calls tool(query="skin")
        # Turn 1: LLM calls tool(query="skin") again with identical arguments
        # Turn 2: LLM stops and outputs final answer
        mock_llm = _MockLLM([
            [ToolCallChunk(id="call_1", name="test_tool", arguments={"query": "skin"})],
            [ToolCallChunk(id="call_2", name="test_tool", arguments={"query": "skin"})],
            [TextChunk("已经为您查到信息")],
        ])

        loop = ReactLoop(llm=mock_llm, tool_registry=reg, max_iterations=5)
        events = []
        async for ev in loop.run("查下护肤方案"):
            events.append(ev)

        # Underlying tool must only be executed ONCE
        self.assertEqual(tool.call_count, 1)

        # Check messages: history should contain 2 ToolResultMessages
        tool_res_msgs = [m for m in loop.messages if isinstance(m, ToolResultMessage)]
        self.assertEqual(len(tool_res_msgs), 2)

        # First result is the real execution
        self.assertIn("foo", tool_res_msgs[0].content)

        # Second result is the synthetic dedupe warning
        self.assertIn("重复调用、状态没变", tool_res_msgs[1].content)

        # Loop completed successfully
        self.assertTrue(any(isinstance(ev, DoneEvent) for ev in events))

    async def test_circuit_breaker_on_repeated_deadlock(self):
        """When LLM ignores warning and repeats the same fingerprint a 3rd time,
        the loop must trip the circuit breaker and yield ErrorEvent instead of spinning 20 times."""
        tool = _CountingTool()
        reg = ToolRegistry()
        reg.register(tool)

        # Turn 0: tool(query="skin") -> count 1
        # Turn 1: tool(query="skin") -> warning (count 2)
        # Turn 2: tool(query="skin") -> deadlock fuse! (count 3)
        mock_llm = _MockLLM([
            [ToolCallChunk(id="call_1", name="test_tool", arguments={"query": "skin"})],
            [ToolCallChunk(id="call_2", name="test_tool", arguments={"query": "skin"})],
            [ToolCallChunk(id="call_3", name="test_tool", arguments={"query": "skin"})],
            [ToolCallChunk(id="call_4", name="test_tool", arguments={"query": "skin"})],
        ])

        loop = ReactLoop(llm=mock_llm, tool_registry=reg, max_iterations=20)
        events = []
        async for ev in loop.run("查下护肤方案"):
            events.append(ev)

        # Underlying tool only ran once
        self.assertEqual(tool.call_count, 1)

        # ReAct loop fused at iteration 2, did NOT spin to 20
        error_events = [ev for ev in events if isinstance(ev, ErrorEvent)]
        self.assertEqual(len(error_events), 1)
        self.assertIn("重复调用工具且状态未发生变化", error_events[0].message)
        tool_res_msgs = [m for m in loop.messages if isinstance(m, ToolResultMessage)]
        self.assertGreaterEqual(len(tool_res_msgs), 3)
        self.assertIn("call_3", [m.call_id for m in tool_res_msgs])
        self.assertTrue(any("deadlock" in m.content for m in tool_res_msgs))


class TestToolOutputTruncation(unittest.TestCase):
    def test_truncation_limits_llm_view_while_keeping_full_text(self):
        long_content = "X" * 5000
        truncated = truncate_tool_output_for_llm(long_content, max_chars=2000)

        self.assertLess(len(truncated), 2200)
        self.assertTrue(truncated.startswith("X" * 2000))
        self.assertIn("工具输出过长（原始长度 5000 字符）", truncated)
        self.assertIn("完整原始数据已保存在底层数据库中", truncated)

    def test_short_content_not_truncated(self):
        short = "Normal short tool output"
        self.assertEqual(truncate_tool_output_for_llm(short), short)


class TestTransientNetworkRetry(unittest.IsolatedAsyncioTestCase):
    async def test_readonly_tool_retries_transient_error_once_and_recovers(self):
        failing_tool = _FailingTool(fail_times=1, exc_factory=lambda: ConnectionError("Remote reset"), tool_category="sync_read")
        runtime = ToolExecutionRuntime()

        call = ToolCall(id="call_1", name="failing_tool", arguments={})
        res = await runtime.invoke(call, failing_tool, ["failing_tool"])

        self.assertTrue(res.ok)
        self.assertIn("recovered", res.content)
        self.assertEqual(failing_tool.attempt_count, 2, "Read-only tool should retry once")

    async def test_write_tool_does_not_retry_on_network_error(self):
        """Write tools must never retry automatically to prevent duplicate side effects."""
        failing_tool = _FailingTool(fail_times=1, exc_factory=lambda: ConnectionError("Remote reset"), tool_category="sync_write")
        runtime = ToolExecutionRuntime()

        call = ToolCall(id="call_1", name="failing_tool", arguments={})
        res = await runtime.invoke(call, failing_tool, ["failing_tool"])

        self.assertFalse(res.ok)
        self.assertEqual(failing_tool.attempt_count, 1, "Write tool must NOT retry automatically")
        self.assertIn("Remote reset", res.content)


if __name__ == "__main__":
    unittest.main()
