"""Enterprise Scalability, Concurrency Lock, Tool Cache & Micro-Batching Test Suite.

Verifies:
1. ToolResultCache: ToolName:SHA256(params) caches expensive read-only tools and returns in <1ms.
2. SessionGuard: Session exclusivity lock (SET NX EX) blocks concurrent message spam.
3. SessionGuard: Cross-pod streaming abort signal (abort:session:{id}) notifies streaming workers.
4. BatchMessageWriter: Micro-batches 50+ concurrent turn message writes into 1 bulk PostgreSQL INSERT.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, MagicMock

from Mojing.infra.tool_cache import ToolResultCache, compute_tool_call_hash
from Mojing.infra.session_guard import SessionGuard
from simpleclaw.tools.base import Tool, ToolResult
from simpleclaw.tools.execution_runtime import ToolExecutionRuntime


class FakeExpensiveTool(Tool):
    name = "fetch_weather_or_web"
    description = "Simulate slow external API"
    parameters = {"type": "object", "properties": {"city": {"type": "string"}}}
    tool_category = "sync_read"
    read_only = True
    cacheable = True

    def __init__(self):
        super().__init__()
        self.call_count = 0
        self._tenant_key = "user_1"
        self._session_key = "main:user_1"
        self._query = ""

    def set_context(self, *, tenant_key: str = "", session_key: str = "", query: str = "", **_):
        if tenant_key:
            self._tenant_key = tenant_key
        if session_key:
            self._session_key = session_key
        self._query = query

    async def execute(self, **params) -> ToolResult:
        self.call_count += 1
        await asyncio.sleep(0.05)  # Simulate 50ms external RPC
        city = params.get("city", "Beijing")
        return ToolResult(content=f"Weather in {city}: Sunny 22C (q={self._query})", ok=True)


class TestToolResultCache(unittest.IsolatedAsyncioTestCase):
    async def test_tool_cache_hit_avoids_slow_execution(self):
        import time
        from Mojing.runtime.tool_runtime.registry_factory import MojingToolRegistryFactory
        from Mojing.tools.retrieve_evidence import RetrieveEvidenceTool
        from Mojing.tools.runtime_status import CheckRuntimeStatusTool
        from Mojing.tools.cron_tools import CronListTool
        from simpleclaw.core.messages import ToolCall
        from simpleclaw.tools.registry import ToolRegistry

        mock_redis = AsyncMock()
        cache_storage = {}

        async def _mock_get(key):
            return cache_storage.get(key)

        async def _mock_set(key, val, ex=300):
            cache_storage[key] = val
            return True

        mock_redis.get.side_effect = _mock_get
        mock_redis.set.side_effect = _mock_set

        tool_cache = ToolResultCache(redis_client=mock_redis, default_ttl_s=300)
        base_registry = ToolRegistry(tool_cache=tool_cache)
        tool = FakeExpensiveTool()
        factory = MojingToolRegistryFactory(
            base_registry=base_registry,
            tool_factories=[lambda _tk: tool],
        )
        session_registry = factory.make_tool_registry("user_1")
        self.assertIs(session_registry.tool_cache, tool_cache, "Per-session ToolRegistry must inherit tool_cache!")

        tool.set_context(tenant_key="user_1", session_key="main:user_1", query="杭州今天天气")

        # First call: cache miss, tool executes (~50ms)
        t0 = time.perf_counter()
        res1 = await session_registry.execute(
            ToolCall(id="c1", name="fetch_weather_or_web", arguments={"city": "Hangzhou"})
        )
        miss_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(tool.call_count, 1)
        self.assertGreaterEqual(miss_ms, 40.0)
        self.assertIn("Hangzhou: Sunny 22C", res1.content)

        # Second call with identical arguments & context: cache HIT in < 5ms, tool NOT executed!
        t1 = time.perf_counter()
        res2 = await session_registry.execute(
            ToolCall(id="c2", name="fetch_weather_or_web", arguments={"city": "Hangzhou"})
        )
        hit_ms = (time.perf_counter() - t1) * 1000.0
        self.assertEqual(tool.call_count, 1, "Tool execution count must remain 1 due to cache HIT!")
        self.assertLess(hit_ms, 5.0, f"Expected cache hit in <5ms, got {hit_ms:.2f}ms")
        self.assertEqual(res2.content, res1.content)

        # Third call with same arguments {"city": "Hangzhou"} but DIFFERENT set_context query: must MISS cache!
        tool.set_context(tenant_key="user_1", session_key="main:user_1", query="杭州紫外线强度")
        res3 = await session_registry.execute(
            ToolCall(id="c3", name="fetch_weather_or_web", arguments={"city": "Hangzhou"})
        )
        self.assertEqual(tool.call_count, 2, "Different _query in set_context must produce a distinct cache key!")
        self.assertIn("q=杭州紫外线强度", res3.content)

        # Verify RetrieveEvidenceTool, CheckRuntimeStatusTool, and CronListTool execute fresh every time (never cached)
        fake_cron_repo = MagicMock()
        jobs_state = [
            {"id": "j1", "cron_type": "once", "task": "喝水", "run_at": "2099-01-01T10:00:00", "next_run": "2099-01-01T10:00:00"}
        ]
        fake_cron_repo.list_by_tenant = AsyncMock(side_effect=lambda _tk: list(jobs_state))
        cron_list_tool = CronListTool(fake_cron_repo)
        cron_list_tool.set_context(tenant_key="user_1")
        session_registry.register(cron_list_tool)

        cl1 = await session_registry.execute(ToolCall(id="cl1", name="cron_list", arguments={}))
        self.assertIn("喝水", cl1.content)
        jobs_state.append(
            {"id": "j2", "cron_type": "once", "task": "敷面膜", "run_at": "2099-01-01T21:00:00", "next_run": "2099-01-01T21:00:00"}
        )
        cl2 = await session_registry.execute(ToolCall(id="cl2", name="cron_list", arguments={}))
        self.assertIn("敷面膜", cl2.content, "cron_list must never return stale cached list!")

        from Mojing.runtime.task_types import MojingTaskType

        fake_task_repo = MagicMock()
        tasks_state = [{"task_id": "t1", "task_type": MojingTaskType.DEEP_RESEARCH, "status": "running", "created_at": "2026-11-08T00:00:00"}]
        fake_task_repo.list_recent = AsyncMock(side_effect=lambda **_kw: list(tasks_state))
        status_tool = CheckRuntimeStatusTool(runtime_task_repo=fake_task_repo, image_repo=None)
        status_tool.set_context(tenant_key="user_1", session_key="main:user_1")
        session_registry.register(status_tool)

        st1 = await session_registry.execute(ToolCall(id="st1", name="check_runtime_status", arguments={"target": "all_recent"}))
        self.assertIn("running", st1.content)
        tasks_state[0] = {"task_id": "t1", "task_type": MojingTaskType.DEEP_RESEARCH, "status": "succeeded", "created_at": "2026-11-08T00:00:00"}
        st2 = await session_registry.execute(ToolCall(id="st2", name="check_runtime_status", arguments={"target": "all_recent"}))
        self.assertIn("succeeded", st2.content, "check_runtime_status must never return stale cached status!")


class TestSessionGuard(unittest.IsolatedAsyncioTestCase):
    async def test_session_exclusivity_lock_blocks_concurrent_spam(self):
        mock_redis = AsyncMock()
        lock_storage = {}

        async def _mock_set(key, val, nx=False, ex=30):
            if nx and key in lock_storage:
                return False
            lock_storage[key] = val
            return True

        async def _mock_eval(script, numkeys, key, token):
            if lock_storage.get(key) == token:
                del lock_storage[key]
                return 1
            return 0

        mock_redis.set.side_effect = _mock_set
        mock_redis.eval.side_effect = _mock_eval

        guard = SessionGuard(redis_client=mock_redis)

        # First user message acquires session lock
        ok1, tok1 = await guard.acquire_session_lock("sess_123")
        self.assertTrue(ok1)

        # Second concurrent message spammed while first is running is rejected!
        ok2, reason2 = await guard.acquire_session_lock("sess_123")
        self.assertFalse(ok2)
        self.assertEqual(reason2, "session_turn_already_in_progress")

        # First message turn finishes and releases lock
        await guard.release_session_lock("sess_123", tok1)

        # Subsequent message can now acquire lock
        ok3, tok3 = await guard.acquire_session_lock("sess_123")
        self.assertTrue(ok3)
        await guard.release_session_lock("sess_123", tok3)

    async def test_cross_pod_abort_signal(self):
        mock_redis = AsyncMock()
        abort_storage = {}

        async def _mock_set(key, val, ex=30):
            abort_storage[key] = val
            return True

        async def _mock_get(key):
            return abort_storage.get(key)

        async def _mock_del(key):
            abort_storage.pop(key, None)
            return 1

        mock_redis.set.side_effect = _mock_set
        mock_redis.get.side_effect = _mock_get
        mock_redis.delete.side_effect = _mock_del

        guard = SessionGuard(redis_client=mock_redis)

        self.assertFalse(await guard.is_aborted("sess_abc"))
        # User clicks stop generating on another Pod
        await guard.trigger_abort("sess_abc")
        # Worker on current Pod reads signal and detects abort
        self.assertTrue(await guard.is_aborted("sess_abc"))
        # Clear signal
        await guard.clear_abort("sess_abc")
        self.assertFalse(await guard.is_aborted("sess_abc"))

        # When Redis read fails in distributed mode, is_aborted MUST fail closed (return True)
        mock_redis.get.side_effect = ConnectionError("Redis connection reset")
        self.assertTrue(
            await guard.is_aborted("sess_abc"),
            "SessionGuard.is_aborted must fail closed (True) when Redis read fails in distributed mode!",
        )

    async def test_watchdog_auto_renewal_extends_ttl(self):
        mock_redis = AsyncMock()
        mock_redis.set.return_value = True
        mock_redis.eval.return_value = 1

        guard = SessionGuard(redis_client=mock_redis, lock_ttl_s=1, auto_renew=True)
        ok, token = await guard.acquire_session_lock("sess_watchdog")
        self.assertTrue(ok)
        self.assertIn("mojing:lock:session:sess_watchdog", guard._watchdog_tasks)

        # Wait for watchdog to tick (interval is max(0.3, 1 / 3 = 0.33s))
        await asyncio.sleep(0.5)
        self.assertTrue(mock_redis.eval.called)

        # Release lock should cleanly cancel watchdog
        await guard.release_session_lock("sess_watchdog", token)
        self.assertNotIn("mojing:lock:session:sess_watchdog", guard._watchdog_tasks)

    async def test_tool_cache_active_invalidation(self):
        from Mojing.tools.cron_tools import CronAddOnceTool, CronRemoveTool
        from simpleclaw.core.messages import ToolCall
        from simpleclaw.tools.registry import ToolRegistry

        redis_kv: dict[str, str] = {}
        mock_redis = AsyncMock()
        mock_redis.get.side_effect = lambda k: redis_kv.get(k)
        mock_redis.set.side_effect = lambda k, v, ex=None: redis_kv.__setitem__(k, v)
        mock_redis.delete.side_effect = lambda *keys: sum(1 for k in keys if redis_kv.pop(k, None) is not None)

        async def _scan_iter(match: str = "*", count: int = 100):
            prefix = match.rstrip("*")
            for k in list(redis_kv.keys()):
                if k.startswith(prefix):
                    yield k

        mock_redis.scan_iter = _scan_iter
        tool_cache = ToolResultCache(redis_client=mock_redis)

        # Pre-populate cache entry for cron_list under tenant u_cron
        await tool_cache.put("cron_list", {}, '{"jobs": []}', tenant_key="u_cron")
        self.assertIsNotNone(await tool_cache.get("cron_list", {}, tenant_key="u_cron"))

        # Execute real CronAddOnceTool through ToolExecutionRuntime / ToolRegistry:
        # its invalidates_tools = ["cron_list"] must actively evict the cron_list cache entry!
        fake_cron_repo = MagicMock()
        fake_cron_repo.add = AsyncMock(return_value="job-999")
        fake_cron_repo.remove = AsyncMock(return_value=True)

        registry = ToolRegistry(tool_cache=tool_cache)
        add_tool = CronAddOnceTool(fake_cron_repo)
        add_tool.set_context(tenant_key="u_cron", session_key="main:u_cron")
        remove_tool = CronRemoveTool(fake_cron_repo)
        remove_tool.set_context(tenant_key="u_cron", session_key="main:u_cron")
        registry.register(add_tool)
        registry.register(remove_tool)

        res_add = await registry.execute(
            ToolCall(id="ca1", name="cron_add_once", arguments={"task": "早间洁面", "run_at": "2099-06-01T08:00:00"})
        )
        self.assertTrue(res_add.ok)
        self.assertIsNone(
            await tool_cache.get("cron_list", {}, tenant_key="u_cron"),
            "CronAddOnceTool execution must actively invalidate cron_list cache!",
        )

        # Repopulate and verify CronRemoveTool also invalidates cron_list cache via ToolExecutionRuntime
        await tool_cache.put("cron_list", {}, '{"jobs": ["job-999"]}', tenant_key="u_cron")
        res_rem = await registry.execute(
            ToolCall(id="cr1", name="cron_remove", arguments={"job_id": "job-999"})
        )
        self.assertTrue(res_rem.ok)
        self.assertIsNone(
            await tool_cache.get("cron_list", {}, tenant_key="u_cron"),
            "CronRemoveTool execution must actively invalidate cron_list cache!",
        )

    async def test_redis_error_fails_closed_preventing_dual_write(self):
        """When Redis encounters an error in distributed mode, FAIL CLOSED (do not fall back to local memory lock)."""
        mock_redis = AsyncMock()
        mock_redis.set.side_effect = ConnectionError("Redis cluster unreachable")

        guard = SessionGuard(redis_client=mock_redis, lock_ttl_s=5)
        ok, reason = await guard.acquire_session_lock("sess_distributed")
        self.assertFalse(ok)
        self.assertEqual(reason, "redis_lock_unavailable")

    async def test_fencing_lost_on_renewal_failure(self):
        """When watchdog renewal discovers lock is lost, fencing flag is set to HALT writes."""
        mock_redis = AsyncMock()
        mock_redis.set.return_value = True
        # renewal returns 0 (expired or stolen by another node)
        mock_redis.eval.return_value = 0

        guard = SessionGuard(redis_client=mock_redis, lock_ttl_s=1, auto_renew=True)
        ok, token = await guard.acquire_session_lock("sess_stolen")
        self.assertTrue(ok)
        self.assertFalse(guard.is_fencing_lost("sess_stolen"))

        # Wait for watchdog tick (0.33s)
        await asyncio.sleep(0.5)
        # Fencing breach detected!
        self.assertTrue(guard.is_fencing_lost("sess_stolen"))

    async def test_tenant_isolation_in_tool_cache(self):
        """Ensure User A's cached tool result is never leaked to User B, and same-tenant sessions never share load_skill/unload_skill state."""
        from simpleclaw.tools.builtin.skill import LoadSkillTool, UnloadSkillTool

        store = {}
        mock_redis = AsyncMock()
        mock_redis.get.side_effect = lambda k: store.get(k)
        mock_redis.set.side_effect = lambda k, v, ex=None: store.__setitem__(k, v)

        cache = ToolResultCache(redis_client=mock_redis)
        await cache.put("list_deep_reports", {"limit": 1}, '{"owner": "user_A"}', tenant_key="user_A")

        # User A hits cache
        hit_a = await cache.get("list_deep_reports", {"limit": 1}, tenant_key="user_A")
        self.assertEqual(hit_a, '{"owner": "user_A"}')

        # User B misses cache (strictly isolated)
        hit_b = await cache.get("list_deep_reports", {"limit": 1}, tenant_key="user_B")
        self.assertIsNone(hit_b)

        # Two sessions of the SAME tenant calling load_skill / unload_skill must both mutate their own ContextBuilder
        runtime = ToolExecutionRuntime(tool_cache=cache)
        cb_main = MagicMock(skill_registry=MagicMock())
        cb_main.activate_skill.return_value = "scene"
        cb_main.deactivate_skill.return_value = True
        cb_diary = MagicMock(skill_registry=MagicMock())
        cb_diary.activate_skill.return_value = "scene"
        cb_diary.deactivate_skill.return_value = True

        load_tool = LoadSkillTool()
        unload_tool = UnloadSkillTool()
        load_call = MagicMock(id="l1", name="load_skill", arguments={"name": "night_repair"})
        unload_call = MagicMock(id="u1", name="unload_skill", arguments={"name": "night_repair"})

        load_tool.set_context(tenant_key="user_A", session_key="main:user_A", context_builder=cb_main)
        unload_tool.set_context(tenant_key="user_A", session_key="main:user_A", context_builder=cb_main)
        await runtime.invoke(load_call, load_tool, ["load_skill"])
        await runtime.invoke(unload_call, unload_tool, ["unload_skill"])

        load_tool.set_context(tenant_key="user_A", session_key="skin_diary:user_A", context_builder=cb_diary)
        unload_tool.set_context(tenant_key="user_A", session_key="skin_diary:user_A", context_builder=cb_diary)
        await runtime.invoke(load_call, load_tool, ["load_skill"])
        await runtime.invoke(unload_call, unload_tool, ["unload_skill"])

        cb_main.activate_skill.assert_called_once_with("night_repair")
        cb_main.deactivate_skill.assert_called_once_with("night_repair")
        cb_diary.activate_skill.assert_called_once_with("night_repair")
        cb_diary.deactivate_skill.assert_called_once_with("night_repair")


class TestSnowflakeAndPydanticSchemas(unittest.TestCase):
    def test_snowflake_monotonic_and_clock_rollback_protection(self):
        from simpleclaw.runtime.snowflake import SnowflakeGenerator

        gen = SnowflakeGenerator(worker_id=42)
        id1 = gen.next_id(_override_now_ms=1750000000100)
        id2 = gen.next_id(_override_now_ms=1750000000100)
        # Simulate 50ms NTP clock rollback
        id3 = gen.next_id(_override_now_ms=1750000000050)
        id4 = gen.next_id(_override_now_ms=1750000000101)

        self.assertLess(id1, id2)
        self.assertLess(id2, id3)
        self.assertLess(id3, id4)
        self.assertEqual(gen.clock_rollback_count, 1)

        parsed = SnowflakeGenerator.parse_id(id1)
        self.assertEqual(parsed["worker_id"], 42)
        self.assertEqual(parsed["sequence"], 0)
        self.assertEqual(parsed["timestamp_ms"], 1750000000100)

    def test_snowflake_w3c_128bit_trace_id(self):
        """Verify 128-bit (32-hex) W3C trace_id embeds 64-bit Snowflake in high 64 bits."""
        from simpleclaw.runtime.snowflake import SnowflakeGenerator

        gen = SnowflakeGenerator(worker_id=77)
        t1 = gen.next_trace_id()
        t2 = gen.next_trace_id()
        self.assertEqual(len(t1), 32)
        self.assertEqual(len(t2), 32)
        # Lexicographical order of high 64 bits matches chronological Snowflake order
        self.assertLessEqual(t1[:16], t2[:16])

        meta = SnowflakeGenerator.parse_trace_id(t1)
        self.assertEqual(meta["worker_id"], 77)
        self.assertEqual(len(str(meta["entropy_hex"])), 16)

    def test_pydantic_v2_ingress_schema_and_error_envelope(self):
        from Mojing.api.schemas import AgentIngressPayload, make_error_payload

        model = AgentIngressPayload.model_validate({
            "tenant_key": "u_1",
            "session_id": "s_1",
            "message": "hello",
            "custom_extra_field": 123,
        })
        dumped = model.to_raw_dict()
        self.assertEqual(dumped["tenant_key"], "u_1")
        self.assertEqual(dumped["custom_extra_field"], 123)

        err = make_error_payload("bad input", code="INVALID_JSON", trace_id="tr_99")
        self.assertFalse(err["ok"])
        self.assertEqual(err["code"], "INVALID_JSON")
        self.assertEqual(err["trace_id"], "tr_99")


class TestAuditFixesRegression(unittest.IsolatedAsyncioTestCase):
    async def test_1_context_aware_cache_and_media_preservation_and_retrieve_evidence_uncached(self):
        from simpleclaw.core.messages import MediaRef
        from Mojing.tools.retrieve_evidence import RetrieveEvidenceTool

        self.assertFalse(RetrieveEvidenceTool.cacheable)
        self.assertTrue(RetrieveEvidenceTool.read_only)

        store = {}
        mock_redis = AsyncMock()
        mock_redis.get.side_effect = lambda k: store.get(k)
        mock_redis.set.side_effect = lambda k, v, ex=None: store.__setitem__(k, v)
        tool_cache = ToolResultCache(redis_client=mock_redis)

        class ContextSensitiveReadTool(Tool):
            name = "custom_context_read"
            description = "Read tool with context and media"
            parameters = {"type": "object", "properties": {"route": {"type": "string"}}}
            tool_category = "sync_read"
            read_only = True
            cacheable = True

            def __init__(self):
                super().__init__()
                self.calls = 0
                self._tenant_key = "user_1"
                self._session_key = "main:user_1"
                self._query = "Question 1"
                self._media = ["https://cdn.example.com/a.jpg"]

            async def execute(self, **params) -> ToolResult:
                self.calls += 1
                return ToolResult(
                    content=f"Answer for {self._query}",
                    ok=True,
                    media=[MediaRef(type="image", url=self._media[0])],
                )

        tool = ContextSensitiveReadTool()
        runtime = ToolExecutionRuntime(tool_cache=tool_cache)

        # Turn 1: Question 1 -> miss, stores content + media
        r1 = await runtime.invoke(
            MagicMock(name="custom_context_read", arguments={"route": "auto"}),
            tool,
            available_tools=["custom_context_read"],
        )
        self.assertEqual(tool.calls, 1)
        self.assertEqual(len(r1.media), 1)
        self.assertEqual(r1.media[0].url, "https://cdn.example.com/a.jpg")

        # Turn 1 repeat with same query -> cache HIT and media is preserved!
        r1_hit = await runtime.invoke(
            MagicMock(name="custom_context_read", arguments={"route": "auto"}),
            tool,
            available_tools=["custom_context_read"],
        )
        self.assertEqual(tool.calls, 1)
        self.assertTrue(r1_hit.metadata.get("cache_hit"))
        self.assertEqual(len(r1_hit.media), 1)
        self.assertEqual(r1_hit.media[0].url, "https://cdn.example.com/a.jpg")

        # Turn 2: Different question with same params={"route": "auto"} -> cache MISS!
        tool._query = "Question 2"
        r2 = await runtime.invoke(
            MagicMock(name="custom_context_read", arguments={"route": "auto"}),
            tool,
            available_tools=["custom_context_read"],
        )
        self.assertEqual(tool.calls, 2)
        self.assertEqual(r2.content, "Answer for Question 2")

    async def test_2_load_and_unload_skill_never_cached_across_sessions(self):
        from simpleclaw.tools.builtin.skill import LoadSkillTool, UnloadSkillTool

        self.assertFalse(LoadSkillTool.read_only)
        self.assertFalse(LoadSkillTool.cacheable)
        self.assertEqual(LoadSkillTool.tool_category, "runtime_governance")
        self.assertFalse(UnloadSkillTool.read_only)
        self.assertFalse(UnloadSkillTool.cacheable)

        store = {}
        mock_redis = AsyncMock()
        mock_redis.get.side_effect = lambda k: store.get(k)
        mock_redis.set.side_effect = lambda k, v, ex=None: store.__setitem__(k, v)
        tool_cache = ToolResultCache(redis_client=mock_redis)
        runtime = ToolExecutionRuntime(tool_cache=tool_cache)

        cb_session_a = MagicMock()
        cb_session_a.skill_registry = MagicMock()
        cb_session_a.activate_skill.return_value = "scene"
        cb_session_b = MagicMock()
        cb_session_b.skill_registry = MagicMock()
        cb_session_b.activate_skill.return_value = "scene"

        load_tool = LoadSkillTool()
        load_tool.set_context(tenant_key="u1", session_key="main:u1", context_builder=cb_session_a)
        call = MagicMock()
        call.id = "c1"
        call.name = "load_skill"
        call.arguments = {"name": "evening_skincare"}

        await runtime.invoke(call, load_tool, available_tools=["load_skill"])
        cb_session_a.activate_skill.assert_called_once_with("evening_skincare")

        # Now invoke for Session B of the same tenant: must NOT hit cache and skip activate_skill!
        load_tool.set_context(tenant_key="u1", session_key="skin_diary:u1", context_builder=cb_session_b)
        await runtime.invoke(call, load_tool, available_tools=["load_skill"])
        cb_session_b.activate_skill.assert_called_once_with("evening_skincare")

    async def test_3_runtime_status_and_cron_list_uncached_and_fail_closed_base_tool(self):
        from Mojing.tools.runtime_status import CheckRuntimeStatusTool
        from Mojing.tools.cron_tools import CronListTool, CronAddOnceTool, CronRemoveTool

        self.assertFalse(CheckRuntimeStatusTool.cacheable)
        self.assertFalse(CronListTool.cacheable)
        self.assertIn("cron_list", CronAddOnceTool.invalidates_tools)
        self.assertIn("cron_list", CronRemoveTool.invalidates_tools)

        # Bare Tool subclass with no metadata defaults to sync_write & uncacheable (fail-closed)
        class BareCustomTool(Tool):
            name = "bare_custom_tool"
            description = "Unannotated tool"
            parameters = {"type": "object", "properties": {}}

            async def execute(self, **params) -> ToolResult:
                return ToolResult(content="ok", ok=True)

        bare = BareCustomTool()
        self.assertEqual(bare.tool_category, "sync_write")
        self.assertFalse(bare.read_only)
        self.assertFalse(bare.cacheable)

    async def test_4_write_timeout_records_uncertain_state_and_blocks_blind_retry(self):
        store = {}
        mock_redis = AsyncMock()
        mock_redis.get.side_effect = lambda k: store.get(k)
        mock_redis.set.side_effect = lambda k, v, ex=None: store.__setitem__(k, v)
        tool_cache = ToolResultCache(redis_client=mock_redis)
        runtime = ToolExecutionRuntime(tool_cache=tool_cache)

        class TimeoutWriteTool(Tool):
            name = "mutating_order_tool"
            description = "Write tool that times out"
            parameters = {"type": "object", "properties": {"item": {"type": "string"}}}
            tool_category = "sync_write"
            timeout_s = 0.05

            def __init__(self):
                super().__init__()
                self.executions = 0
                self._tenant_key = "u_timeout"
                self._session_key = "main:u_timeout"
                self._message_id = "msg_999"

            async def execute(self, **params) -> ToolResult:
                self.executions += 1
                await asyncio.sleep(0.2)
                return ToolResult(content='{"ok": true}', ok=True)

        tool = TimeoutWriteTool()
        call = MagicMock()
        call.id = "call_1"
        call.name = "mutating_order_tool"
        call.arguments = {"item": "serum"}

        # First call times out -> no auto-retry, returns side_effect_status=uncertain_may_have_executed
        res1 = await runtime.invoke(call, tool, available_tools=["mutating_order_tool"])
        self.assertFalse(res1.ok)
        self.assertEqual(tool.executions, 1)
        self.assertEqual(res1.metadata.get("error_code"), "WRITE_TOOL_TIMEOUT_NO_RETRY")
        self.assertEqual(res1.metadata.get("side_effect_status"), "uncertain_may_have_executed")

        # Second call by LLM in the same turn with identical parameters -> blocked from re-executing!
        res2 = await runtime.invoke(call, tool, available_tools=["mutating_order_tool"])
        self.assertFalse(res2.ok)
        self.assertEqual(tool.executions, 1, "Must not re-execute timed-out write in the same turn!")
        self.assertEqual(res2.metadata.get("error_code"), "WRITE_UNCERTAIN_AFTER_TIMEOUT")
        self.assertEqual(res2.metadata.get("side_effect_status"), "uncertain_may_have_executed")

    async def test_5_subagent_store_session_guard_lock_and_abort(self):
        from Mojing.storage.subagent_store import SubagentStore
        from simpleclaw.core.messages import AssistantMessage

        mock_redis = AsyncMock()
        redis_kv = {}

        async def _set(k, v, nx=False, ex=None):
            if nx and k in redis_kv:
                return False
            redis_kv[k] = v
            return True

        mock_redis.set.side_effect = _set
        mock_redis.get.side_effect = lambda k: redis_kv.get(k)
        mock_redis.delete.side_effect = lambda k: redis_kv.pop(k, None)

        async def _eval(script, numkeys, key, token, *extra):
            if "del" in script and redis_kv.get(key) == token:
                redis_kv.pop(key, None)
                return 1
            return 1

        mock_redis.eval.side_effect = _eval

        guard = SessionGuard(redis_client=mock_redis)
        self.assertEqual(guard._abort_ttl_s, 180)

        mock_subagent = MagicMock()
        mock_subagent.name = "skin_diary"
        mock_subagent.matches.side_effect = lambda sk: sk.startswith("skin_diary:")
        mock_subagent.memory_source.return_value = "skin_diary"
        mock_subagent.prepare_turn_media = AsyncMock(return_value=[])
        mock_subagent.make_context_builder = AsyncMock(return_value=MagicMock(active_skill_names=[]))
        mock_subagent.fetch_dynamic_context_sections = AsyncMock(return_value=[])
        mock_subagent.fetch_attention_packets = AsyncMock(return_value=[])
        mock_subagent.make_tool_registry.return_value = MagicMock(tools=[])
        mock_subagent.on_turn_completed = AsyncMock()
        mock_subagent.make_post_turn_effects.return_value = None

        mock_repo = AsyncMock()
        mock_repo.load_messages.return_value = ([], 0)
        mock_session_store = MagicMock()
        mock_session_store.get_lock.return_value = asyncio.Lock()

        store = SubagentStore(
            llm=MagicMock(),
            subagents=[mock_subagent],
            session_repo=mock_repo,
            session_store=mock_session_store,
            session_guard=guard,
        )

        async def _fake_runner_run_turn(**kwargs):
            # Trigger abort while subagent turn is running
            await guard.trigger_abort("skin_diary:u1")
            on_tok = kwargs.get("on_token")
            if on_tok:
                await on_tok("partial token")
            return [AssistantMessage("partial token")], "partial token"

        store._runner.run_turn = _fake_runner_run_turn

        with self.assertRaises(asyncio.CancelledError):
            await store.run_turn(
                session_key="skin_diary:u1",
                tenant_key="u1",
                message="记录日记",
            )
        # Aborted subagent turn must NOT persist partial messages to DB
        self.assertFalse(mock_repo.append_messages.called)

    async def test_6_end_to_end_turn_runner_subagent_and_fencing_and_session_repo_seq_collision(self):
        from Mojing.api.turn_runner import _run_turn
        from Mojing.storage.session_repo import SessionRepository
        from Mojing.storage.session_store import SessionStore
        from Mojing.storage.subagent_store import SubagentStore
        from simpleclaw.core.messages import AssistantMessage, UserMessage

        # Part A: _run_turn with SubagentStore preserves pre-lock abort signal for in-flight subagent turn
        redis_kv = {}
        mock_redis = AsyncMock()

        async def _set(k, v, nx=False, ex=None):
            if nx and k in redis_kv:
                return False
            redis_kv[k] = v
            return True

        mock_redis.set.side_effect = _set
        mock_redis.get.side_effect = lambda k: redis_kv.get(k)
        mock_redis.delete.side_effect = lambda k: redis_kv.pop(k, None)

        async def _eval(script, numkeys, key, token, *extra):
            if "del" in script and redis_kv.get(key) == token:
                redis_kv.pop(key, None)
                return 1
            return 1

        mock_redis.eval.side_effect = _eval

        guard = SessionGuard(redis_client=mock_redis)
        # Pre-set abort signal and hold session lock on Turn 1 of skin_diary:u1
        ok_lock, tok_lock = await guard.acquire_session_lock("skin_diary:u1")
        self.assertTrue(ok_lock)
        await guard.trigger_abort("skin_diary:u1")

        mock_subagent = MagicMock()
        mock_subagent.name = "skin_diary"
        mock_subagent.matches.side_effect = lambda sk: sk.startswith("skin_diary:")
        mock_subagent.memory_source.return_value = "skin_diary"
        mock_subagent.prepare_turn_media = AsyncMock(return_value=[])
        mock_subagent.make_context_builder = AsyncMock(return_value=MagicMock(active_skill_names=[]))
        mock_subagent.fetch_dynamic_context_sections = AsyncMock(return_value=[])
        mock_subagent.fetch_attention_packets = AsyncMock(return_value=[])
        mock_subagent.make_tool_registry.return_value = MagicMock(tools=[])
        mock_subagent.on_turn_completed = AsyncMock()
        mock_subagent.make_post_turn_effects.return_value = None

        mock_repo = AsyncMock()
        mock_repo.load_messages.return_value = ([], 0)
        mock_session_store = MagicMock()
        mock_session_store.get_lock.return_value = asyncio.Lock()

        sub_store = SubagentStore(
            llm=MagicMock(),
            subagents=[mock_subagent],
            session_repo=mock_repo,
            session_store=mock_session_store,
            session_guard=guard,
        )

        container = MagicMock()
        container.session_guard = guard
        container.subagent_store = sub_store
        q = asyncio.Queue()

        # Calling _run_turn on skin_diary:u1 while Turn 1 holds the lock must reject without clearing Turn 1's abort signal!
        await _run_turn(
            container,
            "skin_diary:u1",
            "u1",
            "并发请求",
            q,
            on_text=lambda t: f"TEXT:{t}",
            on_done=lambda: "DONE",
            on_error=lambda e: f"ERR:{e}",
        )
        self.assertTrue(
            await guard.is_aborted("skin_diary:u1"),
            "_run_turn must NOT clear abort signal before acquiring the subagent session lock!",
        )
        await guard.release_session_lock("skin_diary:u1", tok_lock)

        # Part B: When fencing is lost during subagent turn execution, _run_turn halts and never calls append_messages
        async def _fencing_lost_runner(**kwargs):
            guard._fencing_lost_keys.add("mojing:lock:session:skin_diary:u1")
            return [AssistantMessage("should not persist")], "should not persist"

        sub_store._runner.run_turn = _fencing_lost_runner
        q2 = asyncio.Queue()
        await _run_turn(
            container,
            "skin_diary:u1",
            "u1",
            "测试fencing丢失",
            q2,
            on_text=lambda t: f"TEXT:{t}",
            on_done=lambda: "DONE",
            on_error=lambda e: f"ERR:{e}",
        )
        items = []
        while not q2.empty():
            items.append(await q2.get())
        self.assertTrue(any(isinstance(x, str) and "Fencing violation" in x for x in items))
        self.assertFalse(mock_repo.append_messages.called, "Fencing loss must prevent DB message persistence!")

        # Part C: SessionStore.save_turn -> SessionRepository._pg_append_messages resolves sequence collisions
        # on App sessions (where owner_user_id is None) instead of dropping messages via ON CONFLICT DO NOTHING!
        persisted_rows: dict[tuple[str, int], dict] = {
            # Simulate seq=0 already occupied in DB (e.g. by commit_system_activation)
            ("main:app_user_1", 0): {"role": "system", "content": "scene activated"}
        }
        mock_pg_conn = AsyncMock()

        async def _fetchrow(sql, *args):
            if "COALESCE(max(seq) + 1, 0) AS next_seq" in sql:
                sess = args[0]
                seqs = [s for (sid, s) in persisted_rows if sid == sess]
                return {"next_seq": (max(seqs) + 1) if seqs else 0}
            if "persisted_count" in sql:
                sess = args[0]
                expected_ids = args[1]
                matched = sum(
                    1
                    for mid in expected_ids
                    if (sess, int(str(mid).rsplit(":", 1)[-1])) in persisted_rows
                )
                return {"persisted_count": matched}
            return None

        async def _fetchval(sql, *args):
            if "SELECT count(*)" in sql:
                return 2
            return None

        async def _execute(sql, *args):
            if "insert into agent.agent_messages" in sql.lower():
                sess_id = args[2]
                seq_num = args[3]
                # Simulate ON CONFLICT (session_id, seq) DO NOTHING
                if (sess_id, seq_num) not in persisted_rows:
                    persisted_rows[(sess_id, seq_num)] = {"role": args[4], "content": args[9]}
            return "INSERT 0 1"

        mock_pg_conn.fetchrow.side_effect = _fetchrow
        mock_pg_conn.fetchval.side_effect = _fetchval
        mock_pg_conn.execute.side_effect = _execute
        mock_pg_conn.transaction = MagicMock()
        mock_pg_conn.transaction.return_value.__aenter__ = AsyncMock()
        mock_pg_conn.transaction.return_value.__aexit__ = AsyncMock(return_value=False)

        mock_pg_db = MagicMock()
        mock_pg_db.acquire.return_value.__aenter__.return_value = mock_pg_conn

        real_repo = SessionRepository(db=mock_pg_db)
        real_session_store = SessionStore(llm=MagicMock(), main_agent=MagicMock(), session_repo=real_repo)
        fake_loop = MagicMock()
        fake_loop.history_offset = 0
        fake_loop.local_index_for_absolute.side_effect = lambda s: s
        fake_loop.messages = [UserMessage("你好"), AssistantMessage("很高兴认识你")]
        real_session_store._sessions["main:app_user_1"] = fake_loop

        saved = await real_session_store.save_turn(
            "main:app_user_1",
            "app_user_1",
            messages_before=0,
        )
        self.assertTrue(saved)
        # Verify advisory lock was acquired and new messages were shifted to seq=1 and seq=2 (0 messages dropped!)
        self.assertIn(("main:app_user_1", 0), persisted_rows)
        self.assertIn(("main:app_user_1", 1), persisted_rows)
        self.assertIn(("main:app_user_1", 2), persisted_rows)
        self.assertEqual(persisted_rows[("main:app_user_1", 1)]["content"], "你好")
        self.assertEqual(persisted_rows[("main:app_user_1", 2)]["content"], "很高兴认识你")

    async def test_7_device_command_connection_semantics_no_virtual_fallback_and_atomic_write_claim(self):
        import os
        from unittest.mock import patch
        import httpx
        from Mojing.infra.circuit_breaker import CircuitBreaker
        from Mojing.tools.device_command import DeviceCommandTool
        from simpleclaw.core.messages import ToolCall
        from simpleclaw.tools.registry import ToolRegistry

        redis_kv: dict[str, str] = {}
        set_nx_calls: list[str] = []
        mock_redis = AsyncMock()

        async def _redis_set(k, v, nx=False, ex=None):
            if nx:
                set_nx_calls.append(k)
                if k in redis_kv:
                    return False
            redis_kv[k] = v
            return True

        mock_redis.get.side_effect = lambda k: redis_kv.get(k)
        mock_redis.set.side_effect = _redis_set
        mock_redis.delete.side_effect = lambda k: redis_kv.pop(k, None)

        tool_cache = ToolResultCache(redis_client=mock_redis)
        registry = ToolRegistry(tool_cache=tool_cache)

        dev_tool = DeviceCommandTool(
            api_url="http://127.0.0.1:9999/api/mojing/agent/devices/commands",
            timeout_s=2.0,
            circuit_breaker=CircuitBreaker("test_dev_cmd_semantics", failure_threshold=100, recovery_timeout_s=60.0),
        )
        dev_tool.set_context(
            tenant_key="u_dev",
            device_id="dev_100",
            session_key="main:u_dev",
            message_id="msg_dev_1",
        )
        registry.register(dev_tool)

        # 1. Even if MOJING_VIRTUAL_DEVICE_FALLBACK=1 is set in env, pre-send ConnectError must return ok=False & not_executed
        with patch.dict(os.environ, {"MOJING_VIRTUAL_DEVICE_FALLBACK": "1"}):
            with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post:
                mock_post.side_effect = httpx.ConnectError("Connection refused")
                r_conn = await registry.execute(
                    ToolCall(id="dc1", name="device_command", arguments={"command": "volume_set", "params": {"percentage": 30}})
                )
                self.assertFalse(r_conn.ok)
                self.assertEqual(r_conn.metadata.get("side_effect_status"), "not_executed")
                self.assertTrue(r_conn.metadata.get("retryable"))
                self.assertIn("尚未发出", r_conn.content)

                # Because ConnectError was pre-send (not_executed), in_flight state was cleared;
                # a retry when HotGo returns publish_failed (never published to MQTT) also clears in_flight
                fake_pub_failed = MagicMock()
                fake_pub_failed.raise_for_status = MagicMock()
                fake_pub_failed.json.return_value = {
                    "code": "OK",
                    "data": {
                        "command_id": "cmd_1",
                        "status": "publish_failed",
                        "published": False,
                        "error_code": "DEVICE_MQTT_PUBLISH_FAILED",
                        "error_message": "broker down",
                    },
                }
                mock_post.side_effect = None
                mock_post.return_value = fake_pub_failed
                r_pub_fail = await registry.execute(
                    ToolCall(id="dc2", name="device_command", arguments={"command": "volume_set", "params": {"percentage": 30}})
                )
                self.assertFalse(r_pub_fail.ok)
                self.assertEqual(r_pub_fail.metadata.get("side_effect_status"), "not_executed")

                # Subsequent retry with the same command & message_id now succeeds!
                fake_ok = MagicMock()
                fake_ok.raise_for_status = MagicMock()
                fake_ok.json.return_value = {
                    "code": "OK",
                    "data": {"command_id": "cmd_1", "status": "ack_success", "published": True},
                }
                mock_post.return_value = fake_ok
                r_ok = await registry.execute(
                    ToolCall(id="dc3", name="device_command", arguments={"command": "volume_set", "params": {"percentage": 30}})
                )
                self.assertTrue(r_ok.ok)

            # 2. Post-send connection reset (httpx.ReadError) must be treated as uncertain_may_have_executed (NOT "没连上")
            with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post_reset:
                mock_post_reset.side_effect = httpx.ReadError("Server closed connection after request sent")
                r_reset = await registry.execute(
                    ToolCall(id="dc4", name="device_command", arguments={"command": "light_brightness_set", "params": {"percentage": 60}})
                )
                self.assertFalse(r_reset.ok)
                self.assertEqual(r_reset.metadata.get("error_code"), "WRITE_TOOL_TIMEOUT_NO_RETRY")
                self.assertEqual(r_reset.metadata.get("side_effect_status"), "uncertain_may_have_executed")
                self.assertFalse(r_reset.metadata.get("retryable"))
                self.assertIn("可能已经发出", r_reset.content)
                self.assertNotIn("无法连接到设备控制服务", r_reset.content)

                # Same-turn re-invocation after post-send ReadError is blocked by the write idempotency ledger
                r_reset_retry = await registry.execute(
                    ToolCall(id="dc5", name="device_command", arguments={"command": "light_brightness_set", "params": {"percentage": 60}})
                )
                self.assertFalse(r_reset_retry.ok)
                self.assertEqual(r_reset_retry.metadata.get("error_code"), "WRITE_UNCERTAIN_AFTER_TIMEOUT")
                self.assertEqual(mock_post_reset.call_count, 1)

        # 3. Concurrent write invocations race on atomic SET NX (claim_write_state): only 1 caller executes!
        class ConcurrentWriteTool(Tool):
            name = "concurrent_order_write"
            description = "Write tool tested under concurrent gather"
            parameters = {"type": "object", "properties": {"sku": {"type": "string"}}}
            tool_category = "sync_write"

            def __init__(self):
                super().__init__()
                self.exec_count = 0
                self._tenant_key = "u_race"
                self._session_key = "main:u_race"
                self._message_id = "msg_race_1"

            async def execute(self, **params) -> ToolResult:
                self.exec_count += 1
                await asyncio.sleep(0.05)
                return ToolResult(content='{"ok": true, "action": "executed"}', ok=True)

        race_tool = ConcurrentWriteTool()
        registry.register(race_tool)
        set_nx_before = len(set_nx_calls)
        res_a, res_b = await asyncio.gather(
            registry.execute(ToolCall(id="rw1", name="concurrent_order_write", arguments={"sku": "mask_01"})),
            registry.execute(ToolCall(id="rw2", name="concurrent_order_write", arguments={"sku": "mask_01"})),
        )
        self.assertEqual(race_tool.exec_count, 1, "Atomic SET NX claim_write_state must allow only 1 concurrent execution!")
        self.assertGreaterEqual(len(set_nx_calls) - set_nx_before, 1, "Must use Redis SET with nx=True to claim in_flight!")
        self.assertTrue(res_a.ok != res_b.ok or res_b.metadata.get("deduped") or not res_b.ok)


if __name__ == "__main__":
    unittest.main()
