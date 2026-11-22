from __future__ import annotations

import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.context.types import ToolCall  # noqa: E402
from Mojing.infra.circuit_breaker import CircuitBreaker  # noqa: E402
from Mojing.infra.tool_cache import ToolResultCache  # noqa: E402
from Mojing.tools.base import Tool, ToolResult  # noqa: E402
from Mojing.tools.device_command import DeviceCommandTool  # noqa: E402
from Mojing.tools.registry import ToolRegistry  # noqa: E402


class _InMemoryRedisKV:
    """Deterministic async in-memory Redis KV supporting SET NX EX, scan_iter, and fault injection."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.fail_get = False
        self.fail_set = False

    async def get(self, key: str) -> str | None:
        if self.fail_get:
            raise ConnectionError("redis get unavailable")
        return self.kv.get(key)

    async def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:
        del ex
        if self.fail_set:
            raise ConnectionError("redis set unavailable")
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    async def delete(self, *keys: str) -> int:
        deleted = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                deleted += 1
        return deleted

    async def scan_iter(self, match: str = "*", count: int = 100):
        del count
        prefix = match.rstrip("*")
        for k in list(self.kv.keys()):
            if k.startswith(prefix):
                yield k


class _ConcurrencyProbeReadTool(Tool):
    name = "probe_read"
    description = "slow read probe"
    parameters = {"type": "object", "properties": {"id": {"type": "string"}}}
    tool_category = "sync_read"
    read_only = True
    concurrency_safe = True
    cacheable = True

    def __init__(self, tracker: dict[str, int], *, transient_failures: int = 0) -> None:
        super().__init__()
        self._tracker = tracker
        self._remaining_failures = transient_failures

    async def execute(self, id: str = "", **_: Any) -> ToolResult:
        if self._remaining_failures > 0:
            self._remaining_failures -= 1
            raise ConnectionError("transient network drop")
        self._tracker["calls"] += 1
        self._tracker["active_reads"] += 1
        self._tracker["max_reads"] = max(self._tracker["max_reads"], self._tracker["active_reads"])
        if self._tracker["active_writes"] > 0:
            self._tracker["overlap_violations"] += 1
        await asyncio.sleep(0.03)
        self._tracker["active_reads"] -= 1
        return ToolResult(content=json.dumps({"ok": True, "id": id}), ok=True)


class _ConcurrencyProbeWriteTool(Tool):
    name = "probe_write"
    description = "slow write probe"
    parameters = {"type": "object", "properties": {"val": {"type": "string"}}}
    tool_category = "sync_write"
    read_only = False
    concurrency_safe = False
    cacheable = False
    invalidates_tools = ["probe_read"]
    timeout_s = 0.05

    def __init__(self, tracker: dict[str, int], *, hang_s: float = 0.0, hold_event: asyncio.Event | None = None) -> None:
        super().__init__()
        self._tracker = tracker
        self._hang_s = hang_s
        self._hold_event = hold_event

    async def execute(self, val: str = "", **_: Any) -> ToolResult:
        self._tracker["write_calls"] += 1
        self._tracker["active_writes"] += 1
        if self._tracker["active_reads"] > 0 or self._tracker["active_writes"] > 1:
            self._tracker["overlap_violations"] += 1
        if self._hold_event is not None:
            await self._hold_event.wait()
        if self._hang_s > 0:
            await asyncio.sleep(self._hang_s)
        self._tracker["active_writes"] -= 1
        return ToolResult(content=json.dumps({"ok": True, "val": val}), ok=True)


class _ConcurrencyProbeHoldWriteTool(_ConcurrencyProbeWriteTool):
    timeout_s = 2.0


class TestExecutionRuntimeAndCacheBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_rw_concurrency_gate_allows_parallel_reads_and_serializes_writes(self) -> None:
        tracker = {"calls": 0, "write_calls": 0, "active_reads": 0, "active_writes": 0, "max_reads": 0, "overlap_violations": 0}
        reg = ToolRegistry()
        reg.register(_ConcurrencyProbeReadTool(tracker))
        reg.register(_ConcurrencyProbeWriteTool(tracker))

        await asyncio.gather(
            reg.execute(ToolCall(id="r1", name="probe_read", arguments={"id": "1"})),
            reg.execute(ToolCall(id="r2", name="probe_read", arguments={"id": "2"})),
            reg.execute(ToolCall(id="w1", name="probe_write", arguments={"val": "x"})),
            reg.execute(ToolCall(id="r3", name="probe_read", arguments={"id": "3"})),
        )
        self.assertGreaterEqual(tracker["max_reads"], 2, "Read tools should execute concurrently")
        self.assertEqual(tracker["overlap_violations"], 0, "Writes must never overlap reads or writes")

    async def test_write_timeout_transitions_to_uncertain_no_retry_and_concurrent_inflight_dedupes(self) -> None:
        redis = _InMemoryRedisKV()
        cache = ToolResultCache(redis_client=redis)
        tracker = {"calls": 0, "write_calls": 0, "active_reads": 0, "active_writes": 0, "max_reads": 0, "overlap_violations": 0}
        reg = ToolRegistry(tool_cache=cache)
        # hang_s=0.12 > timeout_s=0.05 triggers WRITE_TOOL_TIMEOUT_NO_RETRY
        slow_write = _ConcurrencyProbeWriteTool(tracker, hang_s=0.12)
        reg.register(slow_write)

        ctx = {"tenant_key": "t_idem", "session_key": "s1", "message_id": "msg_1"}
        r1 = await reg.execute(ToolCall(id="w_timeout_1", name="probe_write", arguments={"val": "dup"}), runtime_context=ctx)
        self.assertFalse(r1.ok)
        self.assertEqual(r1.metadata.get("error_code"), "WRITE_TOOL_TIMEOUT_NO_RETRY")

        # Retrying identical call in same turn/message_id MUST stay blocked without hitting tool.execute!
        r2 = await reg.execute(ToolCall(id="w_timeout_2", name="probe_write", arguments={"val": "dup"}), runtime_context=ctx)
        self.assertFalse(r2.ok)
        self.assertEqual(r2.metadata.get("error_code"), "WRITE_UNCERTAIN_AFTER_TIMEOUT")
        self.assertEqual(tracker["write_calls"], 1)

        # Active in-flight write dedupe: two concurrent calls with same idemp key -> second rejected with WRITE_ALREADY_IN_FLIGHT
        gate = asyncio.Event()
        reg2 = ToolRegistry(tool_cache=ToolResultCache(redis_client=_InMemoryRedisKV()))
        inflight_tracker = {"calls": 0, "write_calls": 0, "active_reads": 0, "active_writes": 0, "max_reads": 0, "overlap_violations": 0}
        t_hold = _ConcurrencyProbeHoldWriteTool(inflight_tracker, hold_event=gate)
        reg2.register(t_hold)

        async def _release_soon() -> None:
            await asyncio.sleep(0.02)
            gate.set()

        t_task = asyncio.create_task(reg2.execute(ToolCall(id="w_in1", name="probe_write", arguments={"val": "same"}), runtime_context=ctx))
        # Direct second call while first holds Redis SET NX in-flight key (bypassing local RW lock via runtime directly)
        await asyncio.sleep(0.01)
        r_dup = await reg2._execution_runtime.invoke(
            ToolCall(id="w_in2", name="probe_write", arguments={"val": "same"}),
            t_hold,
            ["probe_write"],
            runtime_context=ctx,
        )
        await _release_soon()
        r_first = await t_task
        self.assertTrue(r_first.ok)
        self.assertFalse(r_dup.ok)
        self.assertEqual(r_dup.metadata.get("error_code"), "WRITE_ALREADY_IN_FLIGHT")

    async def test_readonly_transient_retry_and_cache_tenant_isolation_invalidation(self) -> None:
        redis = _InMemoryRedisKV()
        cache = ToolResultCache(redis_client=redis)
        tracker = {"calls": 0, "write_calls": 0, "active_reads": 0, "active_writes": 0, "max_reads": 0, "overlap_violations": 0}
        reg = ToolRegistry(tool_cache=cache)
        read_tool = _ConcurrencyProbeReadTool(tracker, transient_failures=1)
        write_tool = _ConcurrencyProbeWriteTool(tracker)
        reg.register(read_tool)
        reg.register(write_tool)

        ctx_a = {"tenant_key": "tA", "session_key": "sA", "message_id": "m1"}
        ctx_b = {"tenant_key": "tB", "session_key": "sB", "message_id": "m2"}

        # First call hits 1 transient ConnectionError -> tenacity retries once -> succeeds and populates tA cache
        ra1 = await reg.execute(ToolCall(id="ra1", name="probe_read", arguments={"id": "x"}), runtime_context=ctx_a)
        self.assertTrue(ra1.ok)
        # Second identical call for tA hits cache (no extra tool execution!)
        ra2 = await reg.execute(ToolCall(id="ra2", name="probe_read", arguments={"id": "x"}), runtime_context=ctx_a)
        self.assertTrue(ra2.metadata.get("cache_hit"))
        # Different tenant tB MUST NOT hit tA's cache
        rb1 = await reg.execute(ToolCall(id="rb1", name="probe_read", arguments={"id": "x"}), runtime_context=ctx_b)
        self.assertFalse(rb1.metadata.get("cache_hit", False))
        self.assertEqual(tracker["calls"], 2)

        # Write in tA actively invalidates probe_read ONLY for tA, keeping tB cached
        await reg.execute(ToolCall(id="wa", name="probe_write", arguments={"val": "mut"}), runtime_context=ctx_a)
        ra3 = await reg.execute(ToolCall(id="ra3", name="probe_read", arguments={"id": "x"}), runtime_context=ctx_a)
        rb2 = await reg.execute(ToolCall(id="rb2", name="probe_read", arguments={"id": "x"}), runtime_context=ctx_b)
        self.assertFalse(ra3.metadata.get("cache_hit", False))
        self.assertTrue(rb2.metadata.get("cache_hit"))

    async def test_device_command_boundaries_and_circuit_breaker(self) -> None:
        breaker = CircuitBreaker("test_dev_cmd", failure_threshold=2, recovery_timeout_s=60.0)
        tool = DeviceCommandTool(api_url="http://127.0.0.1:1/device", timeout_s=1.0, circuit_breaker=breaker)

        # 1. Missing device fails closed
        no_dev = await tool.execute(command="volume_up", params={"step": 10})
        self.assertFalse(no_dev.ok)
        self.assertEqual(json.loads(no_dev.content)["status"], "missing_device")

        # 2. Capture photo blocked when capture_photo_enabled=False
        cap_blocked = await tool.execute(
            command="capture_photo",
            params={},
            tenant_key="t1",
            device_id=42,
            session_key="s1",
            capture_photo_enabled=False,
        )
        self.assertFalse(cap_blocked.ok)
        self.assertEqual(json.loads(cap_blocked.content)["status"], "capture_photo_disabled")

        # 3. Repeated connect failures trip isolated circuit breaker -> 3rd call fast-fails with circuit_breaker_open
        for _ in range(2):
            r = await tool.execute(command="volume_up", params={"step": 10}, tenant_key="t1", device_id=42, session_key="s1")
            self.assertFalse(r.ok)
        opened = await tool.execute(command="volume_up", params={"step": 10}, tenant_key="t1", device_id=42, session_key="s1")
        self.assertFalse(opened.ok)
        self.assertEqual(json.loads(opened.content)["status"], "circuit_breaker_open")

    @settings(max_examples=30, deadline=None)
    @given(
        bad_pct=st.one_of(st.integers(max_value=-1), st.integers(min_value=101, max_value=10000)),
        bad_cmd=st.text(min_size=1, max_size=24).filter(
            lambda s: s.strip() not in {
                "volume_up", "volume_down", "volume_set", "capture_photo", "light_color_temp",
                "light_brightness_up", "light_brightness_down", "light_brightness_set",
                "light_preset_mode", "set_idle_timeout", "leaveRoom",
            }
        ),
    )
    def test_property_device_command_rejects_out_of_range_and_unknown_commands(self, bad_pct: int, bad_cmd: str) -> None:
        tool = DeviceCommandTool(api_url="http://127.0.0.1:1/device", timeout_s=1.0)

        async def _run() -> None:
            r_pct = await tool.execute(command="volume_set", params={"percentage": bad_pct}, tenant_key="t1", device_id=42, session_key="s1")
            self.assertFalse(r_pct.ok)
            r_cmd = await tool.execute(command=bad_cmd, params={}, tenant_key="t1", device_id=42, session_key="s1")
            self.assertFalse(r_cmd.ok)

        asyncio.run(_run())

    async def test_write_idempotent_replay_returns_saved_success_and_emits_metrics(self) -> None:
        from Mojing.infra.llm_obs import drain_turn_tool_stats, open_turn, render_prometheus

        redis = _InMemoryRedisKV()
        cache = ToolResultCache(redis_client=redis)
        tracker = {"calls": 0, "write_calls": 0, "active_reads": 0, "active_writes": 0, "max_reads": 0, "overlap_violations": 0}
        reg = ToolRegistry(tool_cache=cache)
        reg.register(_ConcurrencyProbeWriteTool(tracker))
        reg.register(_ConcurrencyProbeReadTool(tracker, transient_failures=1))

        ctx = {"tenant_key": "t_rep", "session_key": "s1", "message_id": "msg_rep"}
        open_turn()
        first = await reg.execute(ToolCall(id="w1", name="probe_write", arguments={"val": "ok"}), runtime_context=ctx)
        self.assertTrue(first.ok)
        self.assertFalse(first.metadata.get("replayed", False))

        second = await reg.execute(ToolCall(id="w2", name="probe_write", arguments={"val": "ok"}), runtime_context=ctx)
        self.assertTrue(second.ok)
        self.assertEqual(second.content, first.content)
        self.assertTrue(second.metadata.get("replayed"))
        self.assertTrue(second.metadata.get("deduped"))
        self.assertEqual(tracker["write_calls"], 1)

        retried_read = await reg.execute(ToolCall(id="r1", name="probe_read", arguments={"id": "77"}), runtime_context=ctx)
        self.assertTrue(retried_read.ok)
        self.assertEqual(retried_read.metadata.get("retry_count"), 1)

        stats = drain_turn_tool_stats()
        self.assertEqual(stats["retries"], 1)
        prom_text = render_prometheus()
        self.assertIn("mojing_tool_idempotent_replays_total", prom_text)
        self.assertIn("mojing_tool_retries_total", prom_text)


if __name__ == "__main__":
    unittest.main()
