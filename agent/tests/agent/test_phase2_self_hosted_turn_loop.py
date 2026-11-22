from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock

from Mojing.llm.messages import AssistantMessage, AssistantMessageChunk, UserMessage

from Mojing.runtime.session_loop import MojingSessionLoop
from Mojing.runtime.side_effects import SideEffectBuffer
from Mojing.tools.base import Tool, ToolResult
from Mojing.tools.execution_runtime import ToolExecutionRuntime


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def set(self, key: str, val: str, *, nx: bool = False, ex: int | None = None) -> bool:
        del ex
        if nx and key in self.store:
            return False
        self.store[key] = val
        return True

    async def eval(self, script: str, numkeys: int, key: str, val: str) -> int:
        del script, numkeys
        if self.store.get(key) == val:
            self.store.pop(key, None)
            return 1
        return 0


class _StubModel:
    def __init__(self, stream_fn) -> None:
        self._stream_fn = stream_fn

    def bind_tools(self, tools):
        del tools
        return self

    async def astream(self, messages, **kwargs):
        del kwargs
        async for chunk in self._stream_fn(messages):
            yield chunk


class _CardTool(Tool):
    name = "mock_card_tool"
    description = "returns a card"
    parameters = {"type": "object", "properties": {}}

    async def execute(self, **kwargs) -> ToolResult:
        del kwargs
        return ToolResult(
            ok=True,
            content=json.dumps(
                {
                    "ok": True,
                    "card": {
                        "schema_version": "1",
                        "card_id": "card-1",
                        "card_kind": "decision",
                        "source_kind": "skincare_cabinet",
                        "title": "确认加入护肤柜",
                        "options": [
                            {"option_id": "confirm", "label": "确认加入", "action_type": "select"},
                            {"option_id": "cancel", "label": "取消", "action_type": "dismiss"},
                        ],
                    },
                },
                ensure_ascii=False,
            ),
        )


class _FailingWriteTool(Tool):
    name = "add_cabinet_product"
    description = "fails to save"
    parameters = {"type": "object", "properties": {}}

    async def execute(self, **kwargs) -> ToolResult:
        del kwargs
        return ToolResult(
            ok=False,
            content=json.dumps(
                {
                    "ok": False,
                    "error_code": "cabinet_save_failed",
                    "message_focus": "护肤柜写入失败，不要说已经加入护肤柜。",
                },
                ensure_ascii=False,
            ),
        )


class Phase2SelfHostedTurnLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_weather_shortcut_requires_city_or_location(self) -> None:
        from Mojing.agent.turn_orchestrator import route_main_turn

        loop = MojingSessionLoop(llm=None, tool_registry=None)
        container = SimpleNamespace(
            weather_service=SimpleNamespace(),
            simple_knowledge_runner=None,
            simple_action_runner=None,
            db=None,
            redis_client=None,
        )

        # Missing city & location -> must NOT enter weather shortcut
        dec_no_loc = await route_main_turn(
            message="今天出门要涂防晒吗",
            loop=loop,
            container=container,
            tenant_key="u1",
            session_key="main:u1",
            forced_lane=None,
        )
        self.assertNotEqual(dec_no_loc.lane, "weather")

        # Pure weather query WITH explicit city -> MUST enter weather shortcut
        dec_with_city = await route_main_turn(
            message="上海今天天气怎么样",
            loop=loop,
            container=container,
            tenant_key="u1",
            session_key="main:u1",
        )
        self.assertEqual(dec_with_city.lane, "weather")
        self.assertEqual(dec_with_city.weather_location, "上海")

    async def test_gate1_first_token_streams_incrementally(self) -> None:
        from Mojing.agent.turn_orchestrator import run_self_hosted_main_turn
        from Mojing.memory.product_grounding import ProductSentenceGate
        from Mojing.safety.stream_gate import StreamSafetyGate

        emitted: list[str] = []

        async def _stream(messages):
            del messages
            yield AssistantMessageChunk(content="早安")
            await asyncio.sleep(0)
            yield AssistantMessageChunk(content="，今天")
            yield AssistantMessageChunk(content="记得防晒。")

        loop = MojingSessionLoop(llm=_StubModel(_stream), tool_registry=None)
        c = SimpleNamespace(
            db=None,
            redis_client=_FakeRedis(),
            simple_knowledge_runner=None,
            simple_action_runner=None,
            weather_service=None,
            chat_model=loop.llm,
        )
        reply_parts: list[str] = []
        product_gate = ProductSentenceGate(allowed=())
        safety_gate = StreamSafetyGate("")
        done_replies: list[str] = []

        async def _on_lane_token(tok: str) -> None:
            for p in product_gate.push(tok):
                for s in safety_gate.push(p):
                    reply_parts.append(s)
                    emitted.append(s)

        async def _flush() -> None:
            t = product_gate.finish()
            if t:
                for s in safety_gate.push(t):
                    reply_parts.append(s)
                    emitted.append(s)
            st = safety_gate.finish()
            if st:
                reply_parts.append(st)
                emitted.append(st)

        await run_self_hosted_main_turn(
            message="请帮我制定今天早上的护肤步骤",
            tenant_key="u1",
            session_key="main:u1",
            turn_ctx={
                "container": c,
                "loop": loop,
                "forced_lane": "hard",
                "reply_parts": reply_parts,
                "tool_result_events": [],
                "product_gate": product_gate,
                "on_lane_token": _on_lane_token,
                "flush_product_gate": _flush,
                "mark_simple_done": lambda txt: done_replies.append(txt),
                "queue": asyncio.Queue(),
                "on_card": None,
                "side_effect_buffer": SideEffectBuffer(),
            },
        )
        self.assertGreaterEqual(len(emitted), 2)
        self.assertEqual("".join(emitted), "早安，今天记得防晒。")
        self.assertEqual(done_replies, ["早安，今天记得防晒。"])

    async def test_gate2_tool_card_pushed_to_client(self) -> None:
        from Mojing.agent.turn_orchestrator import run_self_hosted_main_turn
        from Mojing.memory.product_grounding import ProductSentenceGate
        from Mojing.api.turn_streaming import _extract_card

        tool = _CardTool()
        registry = SimpleNamespace(
            _tools={tool.name: tool},
            execute=lambda call, **kw: ToolExecutionRuntime().invoke(call, tool, [tool.name], **kw),
        )

        async def _stream(messages):
            if not any(getattr(m, "type", "") == "tool" for m in messages):
                yield AssistantMessageChunk(
                    content="",
                    tool_call_chunks=[{"id": "tc1", "name": "mock_card_tool", "args": "{}", "index": 0}],
                )
            else:
                yield AssistantMessageChunk(content="请点击卡片确认。")

        loop = MojingSessionLoop(llm=_StubModel(_stream), tool_registry=registry)
        c = SimpleNamespace(
            db=None,
            redis_client=_FakeRedis(),
            simple_knowledge_runner=None,
            simple_action_runner=None,
            weather_service=None,
            chat_model=loop.llm,
        )
        queue: asyncio.Queue = asyncio.Queue()
        reply_parts: list[str] = []
        product_gate = ProductSentenceGate(allowed=())

        async def _on_tok(tok: str) -> None:
            reply_parts.append(tok)

        await run_self_hosted_main_turn(
            message="帮我准备入柜卡片",
            tenant_key="u1",
            session_key="main:u1",
            turn_ctx={
                "container": c,
                "loop": loop,
                "forced_lane": "hard",
                "reply_parts": reply_parts,
                "tool_result_events": [],
                "product_gate": product_gate,
                "on_lane_token": _on_tok,
                "flush_product_gate": AsyncMock(),
                "mark_simple_done": lambda txt: None,
                "queue": queue,
                "on_card": lambda card: ("card", card),
                "extract_card": _extract_card,
                "side_effect_buffer": SideEffectBuffer(),
            },
        )
        pushed = []
        while not queue.empty():
            pushed.append(await queue.get())
        self.assertTrue(any(item[0] == "card" and item[1]["card_id"] == "card-1" for item in pushed))

    async def test_gate3_barge_in_restores_loop_messages_and_discards_side_effects(self) -> None:
        from Mojing.api import turn_runner

        interrupt_ev = asyncio.Event()
        prior_user = UserMessage(content="之前的问题")
        prior_ai = AssistantMessage(content="之前的回答")
        captured: dict[str, Any] = {}
        committed_payloads: list[dict[str, Any]] = []
        rolled_back_payloads: list[dict[str, Any]] = []

        async def _slow_stream(messages):
            del messages
            buf = captured.get("side_effect_buffer")
            if buf is not None:
                buf.stage(
                    action="staged_cabinet_write",
                    payload={"product": "测试面霜"},
                    commit_fn=lambda p: committed_payloads.append(dict(p)),
                    rollback_fn=lambda p: rolled_back_payloads.append(dict(p)),
                )
            yield AssistantMessageChunk(content="第一段")
            interrupt_ev.set()
            await asyncio.sleep(0.01)
            yield AssistantMessageChunk(content="不该发出的尾部")

        loop = MojingSessionLoop(
            llm=_StubModel(_slow_stream),
            tool_registry=None,
            messages=[prior_user, prior_ai],
        )

        def _capture_turn_context(*_args, **kwargs):
            captured["side_effect_buffer"] = kwargs.get("side_effect_buffer")

        sessions = SimpleNamespace(
            get_lock=lambda sid: asyncio.Lock(),
            get_or_create=AsyncMock(return_value=loop),
            maybe_compress=AsyncMock(),
            save_turn=AsyncMock(return_value=True),
            set_turn_context=_capture_turn_context,
        )
        c = SimpleNamespace(
            sessions=sessions,
            subagent_store=None,
            simple_knowledge_runner=None,
            simple_action_runner=None,
            weather_service=None,
            runtime=None,
            db=None,
            redis_client=_FakeRedis(),
            chat_model=loop.llm,
        )
        q: asyncio.Queue = asyncio.Queue()
        with self.assertRaises(asyncio.CancelledError):
            await turn_runner._run_turn(
                c,
                session_key="main:u_abort",
                tenant_key="u_abort",
                message="新问题被打断",
                queue=q,
                on_text=lambda t: ("t", t),
                on_done=lambda: ("d", None),
                on_error=lambda e: ("e", e),
                interrupt_event=interrupt_ev,
            )
        self.assertEqual([m.content for m in loop.messages], ["之前的问题", "之前的回答"])
        sessions.save_turn.assert_not_awaited()
        self.assertEqual(committed_payloads, [])
        self.assertEqual(rolled_back_payloads, [{"product": "测试面霜"}])
        self.assertEqual(len(captured["side_effect_buffer"]._staged), 0)

    async def test_gate4_factuality_replaces_unverified_completion_claim(self) -> None:
        from Mojing.agent.turn_orchestrator import run_self_hosted_main_turn
        from Mojing.memory.product_grounding import ProductSentenceGate

        tool = _FailingWriteTool()
        registry = SimpleNamespace(
            _tools={tool.name: tool},
            execute=lambda call, **kw: ToolExecutionRuntime().invoke(call, tool, [tool.name], **kw),
        )

        async def _stream(messages):
            if not any(getattr(m, "type", "") == "tool" for m in messages):
                yield AssistantMessageChunk(
                    content="",
                    tool_call_chunks=[{"id": "tc1", "name": "add_cabinet_product", "args": "{}", "index": 0}],
                )
            else:
                yield AssistantMessageChunk(content="已经帮你正式加入护肤柜啦！")

        loop = MojingSessionLoop(llm=_StubModel(_stream), tool_registry=registry)
        c = SimpleNamespace(
            db=None,
            redis_client=_FakeRedis(),
            simple_knowledge_runner=None,
            simple_action_runner=None,
            weather_service=None,
            chat_model=loop.llm,
        )
        reply_parts: list[str] = []
        done_replies: list[str] = []
        product_gate = ProductSentenceGate(allowed=())

        async def _on_tok(tok: str) -> None:
            reply_parts.append(tok)

        await run_self_hosted_main_turn(
            message="把这瓶加入护肤柜",
            tenant_key="u1",
            session_key="main:u1",
            turn_ctx={
                "container": c,
                "loop": loop,
                "forced_lane": "hard",
                "reply_parts": reply_parts,
                "tool_result_events": [],
                "product_gate": product_gate,
                "on_lane_token": _on_tok,
                "flush_product_gate": AsyncMock(),
                "mark_simple_done": lambda txt: done_replies.append(txt),
                "queue": asyncio.Queue(),
                "on_card": None,
                "side_effect_buffer": SideEffectBuffer(),
            },
        )
        final_out = "".join(reply_parts)
        self.assertNotIn("已经帮你正式加入护肤柜", final_out)
        self.assertIn("写入失败", final_out)
        self.assertEqual(done_replies, [final_out])

    async def test_cabinet_list_shortcut_and_exclusions(self) -> None:
        from Mojing.agent.turn_orchestrator import (
            _is_pure_cabinet_list_query,
            route_main_turn,
            run_self_hosted_main_turn,
        )
        from Mojing.memory.product_grounding import ProductSentenceGate
        from Mojing.safety.stream_gate import StreamSafetyGate

        self.assertTrue(_is_pure_cabinet_list_query("我有什么化妆品？"))
        self.assertTrue(_is_pure_cabinet_list_query("护肤柜里有什么"))
        self.assertFalse(_is_pure_cabinet_list_query("我柜子里的防晒霜过期了吗？"))
        self.assertFalse(_is_pure_cabinet_list_query("帮我把理肤泉加入护肤柜"))

        class _FakeCabinetListTool(Tool):
            name = "list_skincare_cabinet_products"
            description = "list"

            async def execute(self, **_kwargs) -> ToolResult:
                return ToolResult(
                    ok=True,
                    content=json.dumps(
                        {"ok": True, "items": [{"brand": "珂润", "product_name": "洁面泡沫"}]},
                        ensure_ascii=False,
                    ),
                )

        tool = _FakeCabinetListTool()

        async def _mini_stream(messages):
            del messages
            yield AssistantMessageChunk(content="你目前的护肤柜里有珂润 洁面泡沫。")

        mini_llm = _StubModel(_mini_stream)
        loop = MojingSessionLoop(
            llm=mini_llm,
            tool_registry=SimpleNamespace(_tools={tool.name: tool}, execute=None),
        )
        c = SimpleNamespace(
            weather_service=None,
            simple_knowledge_runner=None,
            simple_action_runner=None,
            mini_chat_model=mini_llm,
            chat_model=mini_llm,
            runtime=ToolExecutionRuntime(),
        )
        decision = await route_main_turn(
            container=c,
            loop=loop,
            message="我有什么化妆品？",
            tenant_key="u1",
            session_key="main:u1",
        )
        self.assertEqual(decision.lane, "cabinet_list")

        reply_parts: list[str] = []
        done_replies: list[str] = []
        product_gate = ProductSentenceGate(allowed=())

        async def _on_tok(txt: str) -> None:
            reply_parts.append(txt)

        from unittest.mock import patch

        with patch("Mojing.agent.turn_orchestrator._resolve_mini_chat_model", return_value=mini_llm):
            await run_self_hosted_main_turn(
                message="我有什么化妆品？",
                tenant_key="u1",
                session_key="main:u1",
                turn_ctx={
                    "container": c,
                    "loop": loop,
                    "reply_parts": reply_parts,
                    "tool_result_events": [],
                    "product_gate": product_gate,
                    "on_lane_token": _on_tok,
                    "flush_product_gate": AsyncMock(),
                    "mark_simple_done": lambda txt: done_replies.append(txt),
                    "queue": asyncio.Queue(),
                    "on_card": None,
                    "side_effect_buffer": SideEffectBuffer(),
                },
            )
        self.assertIn("珂润", "".join(reply_parts))
        self.assertEqual(done_replies, ["".join(reply_parts)])
