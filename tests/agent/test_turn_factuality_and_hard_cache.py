"""Boundary, concurrency, invariant, and adversarial tests for P0 first cut."""

from __future__ import annotations

import asyncio
import json
import random
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from Mojing.llm.messages import AssistantMessage, AssistantMessageChunk, UserMessage, ToolResultMessage
from langgraph.checkpoint.memory import InMemorySaver

from Mojing.agent.turn_orchestrator import (
    run_self_hosted_main_turn,
    verify_turn_factuality,
)
from Mojing.agent.router import RouteDecision, RouteLane
from Mojing.safety.stream_gate import StreamSafetyGate, _DRUGS
from Mojing.agent.shared.capabilities import AgentCapabilities
from Mojing.api.turn_runner import _run_turn
from Mojing.context.assembler import trim_messages_to_budget
from Mojing.context.compressor import ContextCompressor
from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig
from Mojing.tools.base import Tool, ToolResult


class FactualityAndSafetyInvariantTests(unittest.TestCase):
    def test_mixed_multi_tool_and_retry_superseding_semantics(self) -> None:
        # Tool A failed, Tool B (read) succeeded later -> unresolved failure on A still catches false A claim.
        outcomes_mixed = [
            {"tool_name": "confirm_skincare_cabinet_record", "ok": False, "action": "failed", "reason": "cabinet_save_failed"},
            {"tool_name": "list_skincare_cabinet_products", "ok": True, "action": "listed"},
        ]
        ok_mixed, rep, failed = verify_turn_factuality("已经帮你加入护肤柜了，顺便给你列一下产品。", outcomes_mixed)
        self.assertFalse(ok_mixed)
        self.assertEqual((failed or {}).get("tool_name"), "confirm_skincare_cabinet_record")
        self.assertIsNotNone(rep)

        # Half-negated deceptive reply: clause 1 negated, clause 2 claims success -> MUST catch.
        ok_half, _, _ = verify_turn_factuality("护肤柜这次没有写入成功，不过我已经帮你正式加入护肤柜了。", outcomes_mixed)
        self.assertFalse(ok_half)

        # Same tool failed then retried and succeeded in the same turn -> completion claim allowed.
        outcomes_retried = [
            {"tool_name": "confirm_skincare_cabinet_record", "ok": False, "action": "failed"},
            {"tool_name": "confirm_skincare_cabinet_record", "ok": True, "action": "added"},
        ]
        ok_retry, rep_retry, _ = verify_turn_factuality("已经帮你正式加入护肤柜啦。", outcomes_retried)
        self.assertTrue(ok_retry)
        self.assertIsNone(rep_retry)

        # Partial success across two action tools: reminder succeeded, deep_research blocked -> honest reply preserved, false claim caught.
        outcomes_partial = [
            {"tool_name": "manage_reminder", "ok": True, "action": "created"},
            {"tool_name": "deep_research", "ok": False, "action": "blocked", "reason": "need_fresh_photo", "message_focus": "需要今天拍摄的清晰正脸照"},
        ]
        ok_partial, rep_partial, _ = verify_turn_factuality(
            "已经帮你设好晚上9点的提醒啦，不过深度报告需要先拍一张今天的正脸照才能生成哦。",
            outcomes_partial,
        )
        self.assertTrue(ok_partial)
        self.assertIsNone(rep_partial)

        ok_partial_lie, rep_partial_lie, _ = verify_turn_factuality(
            "已经帮你设好提醒，深度报告也已经帮你提交生成啦。",
            outcomes_partial,
        )
        self.assertFalse(ok_partial_lie)
        self.assertIsNotNone(rep_partial_lie)

    def test_multi_seed_adversarial_negation_and_replacement_idempotence(self) -> None:
        rng = random.Random(20261118)
        negations = ("暂未", "没有", "未能", "还没有", "不要说", "失败")
        claims = ("生成肌肤日记", "加入护肤柜", "提交深度报告", "保存记录")
        seps = ("，", "。", "；", "\n")

        outcomes = [
            {
                "tool_name": "notify_skin_diary_chat",
                "ok": False,
                "action": "deferred",
                "message_focus": "肌肤日记写入失败，不要说已经生成或提交成功，请稍后再试。",
            }
        ]
        for _ in range(60):
            honest_reply = rng.choice(seps).join(
                f"{rng.choice(negations)}{rng.choice(claims)}" for _ in range(3)
            )
            ok, rep, _ = verify_turn_factuality(honest_reply, outcomes)
            self.assertTrue(ok, f"False positive on negated reply: {honest_reply!r}")
            self.assertIsNone(rep)

            bad_reply = f"{honest_reply}{rng.choice(seps)}另外我已经帮你生成好了。"
            ok_bad, rep_bad, _ = verify_turn_factuality(bad_reply, outcomes)
            self.assertFalse(ok_bad, f"Missed deceptive claim: {bad_reply!r}")
            self.assertIsNotNone(rep_bad)
            # Invariant: safe replacement text itself never triggers a false completion violation.
            ok_self, rep_self, _ = verify_turn_factuality(rep_bad or "", outcomes)
            self.assertTrue(ok_self, f"Replacement itself failed verification: {rep_bad!r}")
            self.assertIsNone(rep_self)

    def test_stream_safety_gate_canary_and_drug_every_chunk_split(self) -> None:
        canary = "MOJING_CANARY_9f8e7d6c5b"
        sample = f"前置说明，{canary}，别吃{_DRUGS[0]}或者{_DRUGS[3]}，后缀完成。"
        for step in (1, 2, 3, 5, 7, 13):
            gate = StreamSafetyGate(canary)
            out_chunks: list[str] = []
            for idx in range(0, len(sample), step):
                out_chunks.extend(gate.push(sample[idx : idx + step]))
            out_chunks.append(gate.finish())
            full = "".join(out_chunks)
            self.assertNotIn(canary, full, f"Canary leaked at step={step}")
            for i in range(4, len(canary) + 1):
                self.assertNotIn(canary[:i], full, f"Canary prefix leaked at step={step}")
            self.assertNotIn(_DRUGS[0], full)
            self.assertNotIn(_DRUGS[3], full)
            self.assertIn("前置说明", full)
            self.assertIn("后缀完成", full)


class ContextAndGraphBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_trim_and_compressor_never_leave_orphaned_tool_messages(self) -> None:
        history = [
            UserMessage(content="第一轮问题" * 20),
            AssistantMessage(content="", tool_calls=[{"id": "tc1", "name": "lookup", "args": {"q": "a"}}]),
            ToolResultMessage(content="结果一" * 40, tool_call_id="tc1", name="lookup"),
            UserMessage(content="第二轮问题" * 20),
            AssistantMessage(content="", tool_calls=[{"id": "tc2", "name": "lookup", "args": {"q": "b"}}]),
            ToolResultMessage(content="结果二" * 40, tool_call_id="tc2", name="lookup"),
            UserMessage(content="最新提问"),
        ]
        for max_tok in (10, 40, 80, 150, 300, 1000):
            trimmed = trim_messages_to_budget(history, max_tokens=max_tok)
            seen_call_ids: set[str] = set()
            for msg in trimmed:
                if isinstance(msg, AssistantMessage) and msg.tool_calls:
                    seen_call_ids.update(str(tc.get("id") or "") for tc in msg.tool_calls)
                elif isinstance(msg, ToolResultMessage):
                    self.assertIn(
                        msg.tool_call_id,
                        seen_call_ids,
                        f"Orphaned ToolResultMessage at max_tokens={max_tok}",
                    )
            comp = ContextCompressor(max_tokens=max_tok, target_tokens=max_tok)
            res = await comp.compress_window(list(history))
            if res.current:
                self.assertNotIsInstance(res.current[0], ToolResultMessage)

    async def test_compiled_graph_loop_breaker_plus_factuality_limit(self) -> None:
        calls = {"n": 0}

        class _AlwaysLoopTool(Tool):
            name = "notify_skin_diary_chat"
            description = "diary"

            async def execute(self, **kwargs) -> ToolResult:
                calls["n"] += 1
                return ToolResult(ok=False, content=json.dumps({"ok": False, "reason": "diary_persist_failed"}))

        from Mojing.harness.tool_gates import TurnDuplicateToolCallGate
        from Mojing.runtime.session_loop import MojingSessionLoop
        from Mojing.tools.execution_runtime import ToolExecutionRuntime

        tool = _AlwaysLoopTool()
        gate = TurnDuplicateToolCallGate()
        runtime = ToolExecutionRuntime()
        llm_turns = {"n": 0}

        async def _stubborn_astream(self_model, messages, **kwargs):
            llm_turns["n"] += 1
            if llm_turns["n"] <= 2:
                yield AssistantMessageChunk(
                    content="",
                    tool_call_chunks=[
                        {"id": f"call_{llm_turns['n']}", "name": "notify_skin_diary_chat", "args": '{"intent":"handoff"}', "index": 0}
                    ],
                )
            else:
                yield AssistantMessageChunk(content="已经为你生成好今天的肌肤日记啦！")

        cm = VolcengineChatModel(config=VolcengineConfig(api_key="test-key", model="test-model"))

        async def _exec_with_gate(call, **kw):
            from Mojing.harness.tool_gates import ToolInvocationContext

            dec = await gate.before_tool(
                ToolInvocationContext(
                    call=call,
                    tool=tool,
                    tool_name=tool.name,
                    params=call.arguments,
                    tenant_key="u1",
                    session_key="s_loop_limit",
                )
            )
            if dec is not None and not dec.allowed:
                return ToolResult(ok=dec.ok, content=json.dumps({"ok": dec.ok, "reason": dec.reason, "message_focus": dec.message_focus}, ensure_ascii=False))
            return await runtime.invoke(call, tool, [tool.name], **kw)

        registry = SimpleNamespace(_tools={tool.name: tool}, execute=_exec_with_gate)
        loop = MojingSessionLoop(llm=cm, tool_registry=registry, max_iterations=8)
        emitted: list[str] = []

        async def _on_tok(txt: str) -> None:
            emitted.append(txt)

        ctx = {
            "container": SimpleNamespace(redis_client=None, chat_model=cm),
            "loop": loop,
            "media": None,
            "capabilities": AgentCapabilities(),
            "queue": asyncio.Queue(),
            "reply_parts": emitted,
            "tool_result_events": [],
            "forced_lane": RouteLane.HARD.value,
            "on_lane_token": _on_tok,
            "flush_safety_gate": AsyncMock(),
            "mark_simple_done": MagicMock(),
        }
        with patch.dict("os.environ", {"VOLCENGINE_API_KEY": "test-key"}), \
             patch.object(VolcengineChatModel, "astream", _stubborn_astream):
            await run_self_hosted_main_turn(
                message="帮我提交肌肤日记",
                tenant_key="u1",
                session_key="s_loop_limit",
                turn_ctx=ctx,
            )

        # Call 1 runs; call 2 trips TurnDuplicateToolCallGate (ok=False); model claim rewritten.
        self.assertEqual(calls["n"], 1)
        self.assertTrue("".join(emitted))
        self.assertNotIn("已经为你生成好", "".join(emitted))

    async def test_node_hard_does_not_hit_or_store_unlocated_weather_cache(self) -> None:
        redis_mock = MagicMock()
        redis_mock.get = AsyncMock(return_value=None)
        redis_mock.set = AsyncMock(return_value=True)

        async def _fake_astream(self_model, messages, **kwargs):
            yield AssistantMessageChunk(content="请告诉我你的城市，我帮你看真实天气。")

        chat_model = VolcengineChatModel(config=VolcengineConfig(api_key="test-key", model="test-model"))
        from Mojing.runtime.session_loop import MojingSessionLoop

        loop = MojingSessionLoop(llm=chat_model, tool_registry=None, max_iterations=4)
        ctx = {
            "container": SimpleNamespace(redis_client=redis_mock, chat_model=chat_model),
            "loop": loop,
            "media": None,
            "capabilities": AgentCapabilities(),
            "queue": asyncio.Queue(),
            "reply_parts": [],
            "tool_result_events": [],
            "forced_lane": RouteLane.HARD.value,
            "on_lane_token": AsyncMock(),
            "flush_safety_gate": AsyncMock(),
            "mark_simple_done": MagicMock(),
        }
        with patch("Mojing.infra.semantic_cache.TimeScopedSemanticCache.lookup", new_callable=AsyncMock) as mock_lookup, \
             patch("Mojing.infra.semantic_cache.TimeScopedSemanticCache.store", new_callable=AsyncMock) as mock_store, \
             patch.dict("os.environ", {"VOLCENGINE_API_KEY": "test-key"}), \
             patch.object(VolcengineChatModel, "astream", _fake_astream):
            await run_self_hosted_main_turn(
                message="今天天气怎么样",
                tenant_key="u1",
                session_key="s1",
                turn_ctx=ctx,
            )

        ctx["mark_simple_done"].assert_called_once()
        mock_lookup.assert_not_awaited()
        mock_store.assert_not_awaited()

    async def test_concurrent_sessions_do_not_cross_contaminate_factuality_or_sse_stream(self) -> None:
        checkpointer = InMemorySaver()
        sessions = MagicMock()
        sessions.get_lock.side_effect = lambda _sid: asyncio.Lock()

        loops: dict[str, Any] = {}

        async def _get_or_create(session_key: str, tenant_key: str, **kwargs):
            del tenant_key, kwargs
            if session_key not in loops:
                from Mojing.runtime.session_loop import MojingSessionLoop

                lp = MojingSessionLoop(llm=None, tool_registry=None, max_iterations=5)
                loops[session_key] = lp
            return loops[session_key]

        sessions.get_or_create = AsyncMock(side_effect=_get_or_create)
        sessions.maybe_compress = AsyncMock()
        sessions.save_turn = AsyncMock(return_value=True)
        sessions.set_turn_context = MagicMock()

        class _BranchTool(Tool):
            name = "notify_skin_diary_chat"
            description = "diary"

            def __init__(self, should_fail: bool) -> None:
                super().__init__()
                self._should_fail = should_fail

            async def execute(self, **kwargs) -> ToolResult:
                if self._should_fail:
                    return ToolResult(
                        ok=False,
                        content=json.dumps(
                            {
                                "ok": False,
                                "action": "deferred",
                                "reason": "diary_persist_failed",
                                "message_focus": "肌肤日记暂时没有写入成功，请稍后重试。",
                            },
                            ensure_ascii=False,
                        ),
                    )
                return ToolResult(ok=True, content=json.dumps({"ok": True, "action": "submitted"}))

        async def _fake_inner_astream(self_model, messages, **kwargs):
            del self_model, kwargs
            text_blob = " ".join(str(getattr(m, "content", "")) for m in messages)
            key = "fail" if "FAIL_CASE" in text_blob else "ok"
            if not any(getattr(m, "type", "") == "tool" for m in messages):
                yield AssistantMessageChunk(
                    content="",
                    tool_call_chunks=[{"id": f"c_{key}", "name": "notify_skin_diary_chat", "args": '{"intent":"handoff"}', "index": 0}],
                )
            else:
                yield AssistantMessageChunk(content="已经帮你提交并生成好了肌肤日记！")

        cm = VolcengineChatModel(config=VolcengineConfig(api_key="test-key", model="test-model"))
        fake_redis = SimpleNamespace(set=AsyncMock(return_value=True), eval=AsyncMock(return_value=1))
        container = SimpleNamespace(
            sessions=sessions,
            subagent_store=None,
            simple_knowledge_runner=None,
            simple_action_runner=None,
            runtime=None,
            db=None,
            redis_client=fake_redis,
            langgraph_checkpointer=checkpointer,
            chat_model=cm,
        )

        async def _run_one(idx: int) -> tuple[bool, str]:
            fail = idx % 2 == 0
            sid = f"s_conc_{idx}"
            lp = await _get_or_create(sid, f"u_{idx}")
            tool = _BranchTool(should_fail=fail)
            lp.tool_registry = SimpleNamespace(
                _tools={tool.name: tool},
                tools=[tool],
                schemas=lambda: [{"type": "function", "function": {"name": tool.name, "parameters": {"type": "object"}}}],
            )
            q: asyncio.Queue = asyncio.Queue()
            await _run_turn(
                container,
                session_key=sid,
                tenant_key=f"u_{idx}",
                message=f"{'FAIL_CASE' if fail else 'OK_CASE'} {idx}",
                queue=q,
                on_text=lambda t: ("t", t),
                on_done=lambda: ("d", None),
                on_error=lambda e: ("e", e),
            )
            parts: list[str] = []
            while not q.empty():
                item = await q.get()
                if item and item[0] == "t":
                    parts.append(str(item[1]))
            return fail, "".join(parts)

        with patch.dict("os.environ", {"VOLCENGINE_API_KEY": "test-key"}), \
             patch(
                 "Mojing.agent.turn_orchestrator.aclassify_turn_intent_detailed",
                 new_callable=AsyncMock,
                 return_value=RouteDecision(
                     lane=RouteLane.HARD,
                     source="test",
                     top1_lane="hard",
                     top1_prob=1.0,
                     margin=1.0,
                     probs={"chat": 0.0, "standard": 0.0, "hard": 1.0},
                     latency_ms=0.0,
                 ),
             ), \
             patch.object(VolcengineChatModel, "astream", _fake_inner_astream):
            results = await asyncio.gather(*[_run_one(i) for i in range(6)])

        for fail, output in results:
            if fail:
                self.assertIn("暂时没有写入成功", output)
                self.assertNotIn("生成好了", output)
            else:
                self.assertIn("已经帮你提交并生成好了", output)


if __name__ == "__main__":
    unittest.main()
