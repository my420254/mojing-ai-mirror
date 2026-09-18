"""Fine-grained tool interrupt: cancel reads, skip unsubmitted work, detach writes."""

from __future__ import annotations

import asyncio
import json
import time
import unittest

from simpleclaw.core.events import ToolResultEvent
from simpleclaw.core.loop import ReactLoop
from simpleclaw.core.messages import ToolCall
from simpleclaw.llm.chunks import ToolCallChunk
from simpleclaw.runtime.task_protocol import TaskEnvelope
from simpleclaw.tools.base import Tool, ToolResult
from simpleclaw.tools.interrupt import interrupt_policy_for
from simpleclaw.tools.registry import ToolRegistry


class _ToolCallingLLM:
    def __init__(self, tool_name: str, arguments: dict | None = None) -> None:
        self.tool_name = tool_name
        self.arguments = dict(arguments or {})

    async def stream_with_retry(self, messages, tools=None, **_kwargs):
        del messages, tools
        yield ToolCallChunk(id="call_1", name=self.tool_name, arguments=self.arguments)


class _MultiToolLLM:
    def __init__(self, names: list[str]) -> None:
        self.names = names

    async def stream_with_retry(self, messages, tools=None, **_kwargs):
        del messages, tools
        for index, name in enumerate(self.names, start=1):
            yield ToolCallChunk(id=f"call_{index}", name=name, arguments={})


class _FakeRuntime:
    def __init__(self) -> None:
        self.submitted: list[TaskEnvelope] = []
        self.submit_started = asyncio.Event()
        self.hold_submit = asyncio.Event()
        self.hold_submit.set()

    async def submit_task(self, task: TaskEnvelope, **_) -> str:
        self.submit_started.set()
        await self.hold_submit.wait()
        self.submitted.append(task)
        return "queue-1"


class _SlowReadTool(Tool):
    name = "slow_read"
    description = "slow read"
    parameters = {"type": "object", "properties": {}, "required": []}
    tool_category = "sync_read"
    read_only = True
    concurrency_safe = True

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False
        self.finished = False

    async def execute(self, **_) -> ToolResult:
        self.started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        self.finished = True
        return ToolResult(content="weather")


class _SlowWriteTool(Tool):
    name = "slow_write"
    description = "slow write"
    parameters = {"type": "object", "properties": {}, "required": []}
    tool_category = "sync_write"
    concurrency_safe = True

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False
        self.finished = asyncio.Event()

    async def execute(self, **_) -> ToolResult:
        self.started.set()
        try:
            await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        self.finished.set()
        return ToolResult(content="acked")


class _GatedDurableTool(Tool):
    name = "gated_durable"
    description = "durable that waits before returning the envelope"
    parameters = {"type": "object", "properties": {}, "required": []}
    execution_mode = "durable"
    tool_category = "async_task"

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def prepare_task(self, **_) -> TaskEnvelope:
        self.entered.set()
        await self.release.wait()
        return TaskEnvelope(
            task_type="durable",
            payload={"x": 1},
            stream="test_stream",
            tenant_key="tenant-1",
        )


class _InstantDurableTool(Tool):
    name = "instant_durable"
    description = "durable that prepares immediately"
    parameters = {"type": "object", "properties": {}, "required": []}
    execution_mode = "durable"
    tool_category = "async_task"

    async def prepare_task(self, **_) -> TaskEnvelope:
        return TaskEnvelope(
            task_type="durable",
            payload={"x": 1},
            stream="test_stream",
            tenant_key="tenant-1",
        )


async def _run_until_interrupt(loop: ReactLoop, interrupt_event: asyncio.Event) -> list:
    events = []
    try:
        async for event in loop.run("hi", interrupt_event=interrupt_event):
            events.append(event)
    except asyncio.CancelledError:
        events.append("cancelled")
    return events


class ToolInterruptPolicyTest(unittest.TestCase):
    def test_category_and_mode_select_cancel_or_detach(self) -> None:
        self.assertEqual(interrupt_policy_for(_SlowReadTool()), "cancel")
        self.assertEqual(interrupt_policy_for(_SlowWriteTool()), "detach")
        self.assertEqual(interrupt_policy_for(_GatedDurableTool()), "detach")
        self.assertEqual(interrupt_policy_for(None), "cancel")


class ToolInterruptRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_interrupt_before_invoke_skips_inline_execute(self) -> None:
        tool = _SlowReadTool()
        registry = ToolRegistry()
        registry.register(tool)
        interrupt_event = asyncio.Event()
        interrupt_event.set()

        result = await registry.execute(
            ToolCall(id="1", name="slow_read", arguments={}),
            interrupt_event=interrupt_event,
        )

        payload = json.loads(result.content)
        self.assertFalse(result.ok)
        self.assertEqual(payload["action"], "interrupted")
        self.assertEqual(payload["status"], "not_started")
        self.assertFalse(tool.started.is_set())

    async def test_interrupt_before_submit_skips_durable_task(self) -> None:
        runtime = _FakeRuntime()
        tool = _GatedDurableTool()
        registry = ToolRegistry(runtime_services=runtime)  # type: ignore[arg-type]
        registry.register(tool)
        interrupt_event = asyncio.Event()

        task = asyncio.create_task(
            registry.execute(
                ToolCall(id="1", name="gated_durable", arguments={}),
                interrupt_event=interrupt_event,
            )
        )
        await tool.entered.wait()
        interrupt_event.set()
        tool.release.set()
        result = await asyncio.wait_for(task, timeout=1.0)

        payload = json.loads(result.content)
        self.assertEqual(payload["action"], "interrupted")
        self.assertEqual(payload["status"], "not_submitted")
        self.assertEqual(runtime.submitted, [])


class ToolInterruptLoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_interrupt_cancels_read_and_releases_turn(self) -> None:
        tool = _SlowReadTool()
        registry = ToolRegistry()
        registry.register(tool)
        loop = ReactLoop(llm=_ToolCallingLLM("slow_read"), tool_registry=registry)
        interrupt_event = asyncio.Event()

        consumer = asyncio.create_task(_run_until_interrupt(loop, interrupt_event))
        await asyncio.wait_for(tool.started.wait(), timeout=1.0)
        started = time.monotonic()
        interrupt_event.set()
        events = await asyncio.wait_for(consumer, timeout=1.0)

        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIn("cancelled", events)
        self.assertFalse(any(isinstance(event, ToolResultEvent) for event in events))
        await asyncio.sleep(0)
        self.assertTrue(tool.cancelled)
        self.assertFalse(tool.finished)

    async def test_interrupt_detaches_write_without_waiting_or_cancelling(self) -> None:
        tool = _SlowWriteTool()
        registry = ToolRegistry()
        registry.register(tool)
        loop = ReactLoop(llm=_ToolCallingLLM("slow_write"), tool_registry=registry)
        interrupt_event = asyncio.Event()

        consumer = asyncio.create_task(_run_until_interrupt(loop, interrupt_event))
        await asyncio.wait_for(tool.started.wait(), timeout=1.0)
        started = time.monotonic()
        interrupt_event.set()
        events = await asyncio.wait_for(consumer, timeout=1.0)

        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIn("cancelled", events)
        await asyncio.wait_for(tool.finished.wait(), timeout=1.0)
        self.assertFalse(tool.cancelled)

    async def test_interrupt_does_not_submit_unprepared_durable_task(self) -> None:
        runtime = _FakeRuntime()
        tool = _GatedDurableTool()
        registry = ToolRegistry(runtime_services=runtime)  # type: ignore[arg-type]
        registry.register(tool)
        loop = ReactLoop(llm=_ToolCallingLLM("gated_durable"), tool_registry=registry)
        interrupt_event = asyncio.Event()

        consumer = asyncio.create_task(_run_until_interrupt(loop, interrupt_event))
        await asyncio.wait_for(tool.entered.wait(), timeout=1.0)
        started = time.monotonic()
        interrupt_event.set()
        events = await asyncio.wait_for(consumer, timeout=1.0)
        tool.release.set()
        await asyncio.sleep(0.05)

        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIn("cancelled", events)
        self.assertEqual(runtime.submitted, [])

    async def test_interrupt_lets_in_flight_durable_submit_finish(self) -> None:
        runtime = _FakeRuntime()
        runtime.hold_submit.clear()
        tool = _InstantDurableTool()
        registry = ToolRegistry(runtime_services=runtime)  # type: ignore[arg-type]
        registry.register(tool)
        loop = ReactLoop(llm=_ToolCallingLLM("instant_durable"), tool_registry=registry)
        interrupt_event = asyncio.Event()

        consumer = asyncio.create_task(_run_until_interrupt(loop, interrupt_event))
        await asyncio.wait_for(runtime.submit_started.wait(), timeout=1.0)
        started = time.monotonic()
        interrupt_event.set()
        events = await asyncio.wait_for(consumer, timeout=1.0)
        runtime.hold_submit.set()
        await asyncio.sleep(0.05)

        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIn("cancelled", events)
        self.assertEqual(len(runtime.submitted), 1)

    async def test_interrupt_cancels_read_but_keeps_write(self) -> None:
        read_tool = _SlowReadTool()
        write_tool = _SlowWriteTool()
        registry = ToolRegistry()
        registry.register(read_tool)
        registry.register(write_tool)
        loop = ReactLoop(
            llm=_MultiToolLLM(["slow_read", "slow_write"]),
            tool_registry=registry,
        )
        interrupt_event = asyncio.Event()

        consumer = asyncio.create_task(_run_until_interrupt(loop, interrupt_event))
        await asyncio.wait_for(read_tool.started.wait(), timeout=1.0)
        await asyncio.wait_for(write_tool.started.wait(), timeout=1.0)
        interrupt_event.set()
        events = await asyncio.wait_for(consumer, timeout=1.0)
        await asyncio.wait_for(write_tool.finished.wait(), timeout=1.0)
        await asyncio.sleep(0)

        self.assertIn("cancelled", events)
        self.assertTrue(read_tool.cancelled)
        self.assertFalse(write_tool.cancelled)


if __name__ == "__main__":
    unittest.main()
