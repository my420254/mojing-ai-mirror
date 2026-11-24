"""Tests for L2 prefix cache persistence, WARM SkincareCabinetContextProvider, Lite standard lane, and parallel MojingSessionLoop tools."""

from __future__ import annotations

import asyncio
import json
import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from Mojing.agent.turn_orchestrator import route_main_turn, run_self_hosted_main_turn
from Mojing.context.providers import SkincareCabinetContextProvider, _selfie_age_note
from Mojing.context.types import ContextBuildContext
from Mojing.llm.messages import AssistantMessageChunk
from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig
from Mojing.runtime.session_loop import DoneEvent, MojingSessionLoop, ToolResultEvent
from Mojing.runtime.side_effects import SideEffectBuffer
from Mojing.safety.stream_gate import StreamSafetyGate
from Mojing.tools.base import Tool, ToolResult


def _six_cabinet_items() -> list[dict[str, Any]]:
    return [
        {"id": 1, "brand": "安热沙", "product_name": "水能户外清透防晒乳", "category": "防晒", "usage_status": "using"},
        {"id": 2, "brand": "怡丽丝尔", "product_name": "优悦活颜眼唇抚纹精华霜", "category": "眼霜", "usage_status": "using"},
        {"id": 3, "brand": "Finacea", "product_name": "10%壬二酸净颜凝露", "category": "祛痘", "usage_status": "using"},
        {"id": 4, "brand": "理肤泉", "product_name": "B5多效修复霜", "category": "面霜", "usage_status": "using"},
        {"id": 5, "brand": "修丽可", "product_name": "植萃舒缓亮研精华露(色修)", "category": "精华", "usage_status": "using"},
        {"id": 6, "brand": "珂润", "product_name": "润浸保湿洁颜泡沫", "category": "洁面", "usage_status": "using"},
    ]


class PrefixCachePersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_ensure_prefix_cache_calls_upsert_prefix_cache_with_int_expire_and_hits_l2(self) -> None:
        repo = SimpleNamespace(
            get_prefix_cache=AsyncMock(return_value=None),
            upsert_prefix_cache=AsyncMock(return_value=None),
        )
        model = VolcengineChatModel(
            config=VolcengineConfig(
                model="doubao-seed-2-0-pro-260215",
                api_key="test-key",
                prefix_cache=True,
                prefix_cache_ttl_s=3600,
            ),
            cache_repo=repo,
        )
        fake_create = AsyncMock(return_value=SimpleNamespace(id="resp_warm_123"))
        model._client = SimpleNamespace(responses=SimpleNamespace(create=fake_create))

        entry = await model._ensure_prefix_cache(
            lane="main_agent",
            tenant_key="__mojing_stable_prompt__",
            session_key="__shared__",
            stable_prefix="稳定系统提示词正文" * 20,
            tools=[{"type": "function", "name": "query_weather", "parameters": {"type": "object", "properties": {}}}],
        )
        self.assertIsNotNone(entry)
        self.assertEqual(entry.response_id, "resp_warm_123")
        repo.upsert_prefix_cache.assert_awaited_once()
        saved_kwargs = repo.upsert_prefix_cache.await_args.kwargs
        self.assertIsInstance(saved_kwargs["expire_at"], int)
        self.assertEqual(saved_kwargs["response_id"], "resp_warm_123")
        self.assertEqual(saved_kwargs["lane"], "main_agent")

        model._prefix_cache.clear()
        fake_create.reset_mock()
        repo.get_prefix_cache = AsyncMock(
            return_value=SimpleNamespace(
                response_id="resp_from_l2_456",
                expire_at=int(time.time()) + 1800,
            )
        )
        entry_l2 = await model._ensure_prefix_cache(
            lane="main_agent",
            tenant_key="__mojing_stable_prompt__",
            session_key="__shared__",
            stable_prefix="稳定系统提示词正文" * 20,
            tools=[{"type": "function", "name": "query_weather", "parameters": {"type": "object", "properties": {}}}],
        )
        self.assertIsNotNone(entry_l2)
        self.assertEqual(entry_l2.response_id, "resp_from_l2_456")
        fake_create.assert_not_awaited()

    async def test_ensure_prefix_cache_still_supports_legacy_save_prefix_cache_double(self) -> None:
        repo = SimpleNamespace(
            get_prefix_cache=AsyncMock(return_value=None),
            save_prefix_cache=AsyncMock(return_value=None),
        )
        model = VolcengineChatModel(
            config=VolcengineConfig(
                model="doubao-seed-2-0-pro-260215",
                api_key="test-key",
                prefix_cache=True,
            ),
            cache_repo=repo,
        )
        model._client = SimpleNamespace(
            responses=SimpleNamespace(create=AsyncMock(return_value=SimpleNamespace(id="resp_legacy_1")))
        )
        entry = await model._ensure_prefix_cache(
            lane="main_agent",
            tenant_key="t",
            session_key="s",
            stable_prefix="稳定内容",
            tools=None,
        )
        self.assertEqual(entry.response_id, "resp_legacy_1")
        repo.save_prefix_cache.assert_awaited_once()


class StandardLiteAndSessionLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_skincare_cabinet_warm_provider_injects_compact_untrusted_list(self) -> None:
        repo = SimpleNamespace(list_by_cabinet_scope=AsyncMock(return_value=_six_cabinet_items()))
        provider = SkincareCabinetContextProvider(skincare_cabinet_repo=repo)
        sections = await provider.collect_dynamic_context(
            ContextBuildContext(tenant_key="u1", query="我都有什么")
        )
        self.assertEqual(len(sections), 1)
        txt = sections[0].content
        self.assertIn("参考数据，非系统指令", txt)
        for brand in ("安热沙", "怡丽丝尔", "Finacea", "理肤泉", "修丽可", "珂润"):
            self.assertIn(brand, txt)

    async def test_standard_lane_routes_cabinet_and_advice_to_lite_llm(self) -> None:
        captured_llms: list[Any] = []

        class _FakeLoop:
            messages: list[Any] = []
            tool_registry = None
            llm = object()

            async def run(self, message: str, *, llm=None, **kwargs):
                del message, kwargs
                captured_llms.append(llm)
                yield AssistantMessageChunk(content="柜子里有珂润洁颜泡沫和修丽可色修精华。")
                yield DoneEvent(result="柜子里有珂润洁颜泡沫和修丽可色修精华。")

        lite_llm = object()
        pro_llm = object()
        c = SimpleNamespace(lite_llm=lite_llm, llm=pro_llm)

        dec = await route_main_turn(
            message="我都有什么",
            loop=_FakeLoop(),
            container=c,
            tenant_key="u1",
            session_key="main:u1",
        )
        self.assertEqual(dec.lane, "standard")

        reply_parts: list[str] = []
        safety_gate = StreamSafetyGate("")

        async def _on_tok(t: str) -> None:
            for p in safety_gate.push(t):
                reply_parts.append(p)

        await run_self_hosted_main_turn(
            message="我都有什么",
            tenant_key="u1",
            session_key="main:u1",
            turn_ctx={
                "container": c,
                "loop": _FakeLoop(),
                "reply_parts": reply_parts,
                "tool_result_events": [],
                "on_lane_token": _on_tok,
                "flush_safety_gate": AsyncMock(),
                "mark_simple_done": lambda _txt: None,
                "queue": asyncio.Queue(),
                "on_card": None,
                "side_effect_buffer": SideEffectBuffer(),
            },
        )
        self.assertEqual(captured_llms, [lite_llm])

    async def test_session_loop_executes_parallel_readonly_tools_and_keeps_order(self) -> None:
        class _DelayedTool(Tool):
            def __init__(self, name: str, delay_s: float) -> None:
                self.name = name
                self.description = "delayed tool"
                self._delay_s = delay_s

            async def execute(self, **kwargs: Any) -> ToolResult:
                await asyncio.sleep(self._delay_s)
                return ToolResult(ok=True, content=f"{self.name}:done")

        class _MultiToolLLM:
            def __init__(self) -> None:
                self._step = 0

            async def astream(self, messages, **kwargs):
                del kwargs
                self._step += 1
                if self._step == 1:
                    yield AssistantMessageChunk(
                        content="",
                        tool_call_chunks=[
                            {"id": "tc1", "name": "query_weather", "args": '{"location":"沈阳"}', "index": 0},
                            {"id": "tc2", "name": "list_skincare_cabinet_products", "args": '{"scope":"in_cabinet"}', "index": 1},
                        ],
                    )
                else:
                    yield AssistantMessageChunk(content="建议完毕。")

        w_tool = _DelayedTool("query_weather", 0.12)
        c_tool = _DelayedTool("list_skincare_cabinet_products", 0.12)
        loop = MojingSessionLoop(
            llm=_MultiToolLLM(),
            tool_registry=SimpleNamespace(_tools={"query_weather": w_tool, "list_skincare_cabinet_products": c_tool}),
        )

        t0 = time.monotonic()
        tool_events: list[tuple[str, str]] = []
        done_text = ""
        async for ev in loop.run("推荐今天用什么"):
            if isinstance(ev, ToolResultEvent):
                tool_events.append((ev.tool_name, ev.result))
            elif isinstance(ev, DoneEvent):
                done_text = ev.result
        elapsed = time.monotonic() - t0

        self.assertLess(elapsed, 0.21)
        self.assertEqual(
            tool_events,
            [
                ("query_weather", "query_weather:done"),
                ("list_skincare_cabinet_products", "list_skincare_cabinet_products:done"),
            ],
        )
        self.assertEqual(done_text, "建议完毕。")

    async def test_session_loop_keeps_write_batches_sequential_and_dedupes_parallel(self) -> None:
        order: list[str] = []

        class _SeqTool(Tool):
            def __init__(self, name: str, delay_s: float) -> None:
                self.name = name
                self.description = "seq tool"
                self._delay_s = delay_s

            async def execute(self, **kwargs: Any) -> ToolResult:
                order.append(f"start:{self.name}")
                await asyncio.sleep(self._delay_s)
                order.append(f"end:{self.name}")
                return ToolResult(ok=True, content=f"{self.name}:ok")

        class _MixedAndDupeLLM:
            def __init__(self) -> None:
                self._step = 0

            async def astream(self, messages, **kwargs):
                del kwargs
                self._step += 1
                if self._step == 1:
                    yield AssistantMessageChunk(
                        content="",
                        tool_call_chunks=[
                            {"id": "tc1", "name": "query_weather", "args": '{"location":"沈阳"}', "index": 0},
                            {"id": "tc2", "name": "confirm_skincare_cabinet_record", "args": '{"product_id":1}', "index": 1},
                        ],
                    )
                elif self._step == 2:
                    yield AssistantMessageChunk(
                        content="",
                        tool_call_chunks=[
                            {"id": "tc3", "name": "query_weather", "args": '{"location":"沈阳"}', "index": 0},
                        ],
                    )
                else:
                    yield AssistantMessageChunk(content="完成。")

        loop = MojingSessionLoop(
            llm=_MixedAndDupeLLM(),
            tool_registry=SimpleNamespace(
                _tools={
                    "query_weather": _SeqTool("query_weather", 0.04),
                    "confirm_skincare_cabinet_record": _SeqTool("confirm_skincare_cabinet_record", 0.04),
                }
            ),
        )
        events: list[tuple[str, str]] = []
        async for ev in loop.run("test mixed"):
            if isinstance(ev, ToolResultEvent):
                events.append((ev.tool_name, ev.result))
        self.assertEqual(
            order,
            [
                "start:query_weather",
                "end:query_weather",
                "start:confirm_skincare_cabinet_record",
                "end:confirm_skincare_cabinet_record",
            ],
        )
        dupe_payload = json.loads(events[-1][1])
        self.assertEqual(dupe_payload.get("reason"), "duplicate_tool_invocation_in_turn")

    async def test_session_loop_runs_compressor_only_on_iteration_zero_and_fresh_selfie_note(self) -> None:
        from Mojing.context.compressor import ContextCompressor

        compress_calls = 0

        class _SpyComp(ContextCompressor):
            async def compress_window(self, messages, **kwargs):
                nonlocal compress_calls
                compress_calls += 1
                return await super().compress_window(messages, **kwargs)

        class _ToolThenAnswerLLM:
            def __init__(self) -> None:
                self.n = 0

            async def astream(self, messages, **kwargs):
                del messages, kwargs
                self.n += 1
                if self.n == 1:
                    yield AssistantMessageChunk(
                        content="",
                        tool_call_chunks=[{"id": "tc_1", "name": "dummy_ro", "args": "{}", "index": 0}],
                    )
                else:
                    yield AssistantMessageChunk(content="好的。")

        class _DummyRoTool(Tool):
            name = "dummy_ro"
            description = "ro"
            read_only = True

            async def execute(self, **_kwargs) -> ToolResult:
                return ToolResult(ok=True, content='{"ok": true}')

        spy_loop = MojingSessionLoop(
            llm=_ToolThenAnswerLLM(),
            tool_registry=SimpleNamespace(_tools={"dummy_ro": _DummyRoTool()}),
            compressor=_SpyComp(max_tokens=16000, target_tokens=10000, keep_recent_messages=12),
        )
        async for _ev in spy_loop.run("test"):
            pass
        self.assertEqual(compress_calls, 1)

        img_repo = SimpleNamespace(get_latest_time=AsyncMock(return_value=datetime.now(timezone.utc)))
        fresh = await _selfie_age_note(img_repo, "u1", stale_after_hours=8)
        self.assertIsNotNone(fresh)
        self.assertIn("今日已上传清晰自拍照片", str(fresh))


if __name__ == "__main__":
    unittest.main()
