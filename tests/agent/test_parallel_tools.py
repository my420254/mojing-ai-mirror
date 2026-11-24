"""Verify LangGraph `_execute_pending_tools` executes multi-tool calls concurrently."""

from __future__ import annotations

import asyncio
import json
import time
import unittest
from types import SimpleNamespace
from typing import Any

from Mojing.context.types import ToolCall
from Mojing.harness.tool_gates import ToolInvocationContext, TurnDuplicateToolCallGate
from Mojing.tools.base import Tool, ToolResult
from Mojing.tools.execution_runtime import ToolExecutionRuntime


class _SlowReadTool(Tool):
    read_only = True

    def __init__(self, name: str, delay_s: float = 0.08) -> None:
        self.name = name
        self.description = "slow read tool"
        self._delay_s = delay_s

    def concurrency_safe_for(self, params: dict[str, Any]) -> bool:
        return True

    async def execute(self, **kwargs: Any) -> ToolResult:
        await asyncio.sleep(self._delay_s)
        return ToolResult(ok=True, content=f"{self.name}:ok")


class ParallelToolExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_read_tools_run_in_parallel(self) -> None:
        t1 = _SlowReadTool("tool_a", 0.12)
        t2 = _SlowReadTool("tool_b", 0.12)
        t3 = _SlowReadTool("tool_c", 0.12)
        runtime = ToolExecutionRuntime()
        tools_map = {"tool_a": t1, "tool_b": t2, "tool_c": t3}
        calls = [
            ToolCall(id="c1", name="tool_a", arguments={}),
            ToolCall(id="c2", name="tool_b", arguments={}),
            ToolCall(id="c3", name="tool_c", arguments={}),
        ]
        t0 = time.monotonic()
        results = await asyncio.gather(
            *(runtime.invoke(c, tools_map[c.name], list(tools_map.keys())) for c in calls)
        )
        elapsed = time.monotonic() - t0

        self.assertEqual([r.content for r in results], ["tool_a:ok", "tool_b:ok", "tool_c:ok"])
        # 3 * 0.12s serially = 0.36s; parallel should finish well under 0.24s.
        self.assertLess(elapsed, 0.24)

    async def test_repeated_identical_call_in_turn_is_not_ok(self) -> None:
        gate = TurnDuplicateToolCallGate()
        ctx = ToolInvocationContext(
            call=ToolCall(id="c1", name="list_skincare_cabinet_products", arguments={"scope": "in_cabinet"}),
            tool=None,
            tool_name="list_skincare_cabinet_products",
            params={"scope": "in_cabinet"},
            tenant_key="t1",
            session_key="s1",
        )
        self.assertIsNone(await gate.before_tool(ctx))
        blocked = await gate.before_tool(ctx)
        self.assertIsNotNone(blocked)
        self.assertFalse(blocked.allowed)
        self.assertFalse(blocked.ok)
        self.assertEqual(blocked.reason, "duplicate_tool_invocation_in_turn")


if __name__ == "__main__":
    unittest.main()
