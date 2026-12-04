"""Tests for LangGraph 8-node orchestration, VolcengineChatModel, and barge-in rollback."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from Mojing.llm.messages import AssistantMessage, UserMessage, SystemMessage, ToolResultMessage

from Mojing.llm.base import LLMProvider
from Mojing.llm.messages import AssistantMessageChunk, ToolCallChunk
from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig
from Mojing.runtime.side_effects import SideEffectBuffer

from Mojing.agent.turn_orchestrator import route_main_turn
from Mojing.agent.router import RouteLane
from Mojing.api.turn_runner import _run_turn
from Mojing.tools.skincare_cabinet import MutateSkincareCabinetTool


class VolcengineChatModelTest(unittest.IsolatedAsyncioTestCase):
    async def test_preserves_prefix_cache_metadata_and_streams_chunks(self) -> None:
        from Mojing.llm.messages import AssistantMessageChunk

        chat_model = VolcengineChatModel(config=VolcengineConfig(api_key="test", model="test-model")).bind_tools(
            [{"type": "function", "function": {"name": "query_weather", "parameters": {"type": "object"}}}]
        )
        seen = {}

        async def _fake_astream(self_or_msgs, messages=None, **kwargs):
            seen["messages"] = list(messages if messages is not None else self_or_msgs)
            seen["tools"] = kwargs.get("tools")
            yield AssistantMessageChunk(content="你好")
            yield AssistantMessageChunk(
                content="",
                tool_call_chunks=[{"id": "call_1", "name": "query_weather", "args": '{"location":"上海"}', "index": 0}],
            )

        msgs = [
            SystemMessage(
                content="stable-prefix",
                additional_kwargs={
                    "cache_scope": "stable_prefix",
                    "tenant_key": "t1",
                },
            ),
            UserMessage(content="上海天气"),
            AssistantMessage(content="", tool_calls=[{"id": "c0", "name": "ping", "args": {"x": 1}}]),
            ToolResultMessage(content="pong", tool_call_id="c0"),
        ]
        from unittest.mock import patch
        with patch.object(VolcengineChatModel, "astream", _fake_astream):
            res = await chat_model.ainvoke(msgs)
        self.assertEqual(res.content, "你好")
        self.assertEqual(len(res.tool_calls), 1)
        self.assertEqual(res.tool_calls[0]["name"], "query_weather")
        self.assertEqual(res.tool_calls[0]["args"], {"location": "上海"})
        self.assertIsNotNone(seen.get("tools") or getattr(chat_model, "bound_tools", None))

    async def test_prepare_request_never_combines_previous_response_id_with_tool_choice(self) -> None:
        from unittest.mock import AsyncMock, patch
        from Mojing.llm.volcengine_chat_model import PrefixCacheEntry

        base_model = VolcengineChatModel(
            config=VolcengineConfig(api_key="test", model="test-model", prefix_cache=True)
        )
        tools = [{"type": "function", "function": {"name": "query_weather", "parameters": {"type": "object"}}}]
        msgs = [
            SystemMessage(
                content="stable-prefix",
                additional_kwargs={
                    "cache_scope": "stable_prefix",
                    "tenant_key": "t1",
                },
            ),
            UserMessage(content="上海天气"),
        ]
        cached_entry = PrefixCacheEntry(
            response_id="resp_cached_1",
            expire_at=9999999999.0,
            created_at=0.0,
            prefix_hash="ph",
        )

        with patch.object(VolcengineChatModel, "_lookup_prefix_cache", AsyncMock(return_value=cached_entry)):
            auto_model = base_model.bind_tools(tools, tool_choice="auto")
            auto_kwargs = await auto_model._prepare_request(msgs, tools=tools, stream=True)
            self.assertEqual(auto_kwargs.get("previous_response_id"), "resp_cached_1")
            self.assertNotIn("tool_choice", auto_kwargs)

            none_model = base_model.bind_tools(tools, tool_choice="none")
            none_kwargs = await none_model._prepare_request(msgs, tools=tools, stream=True)
            self.assertNotIn("previous_response_id", none_kwargs)
            self.assertEqual(none_kwargs.get("tool_choice"), "none")
            self.assertIn("tools", none_kwargs)

            unbound_model = base_model.bind_tools([])
            self.assertIsNone(unbound_model.bound_tools)
            self.assertIsNone(unbound_model.tool_choice)

    async def test_closing_step_unbinds_tools_and_emits_error_when_empty(self) -> None:
        from Mojing.llm.messages import AssistantMessageChunk
        from Mojing.runtime.session_loop import ErrorEvent, MojingSessionLoop
        from Mojing.tools.base import Tool, ToolResult
        from Mojing.tools.execution_runtime import ToolExecutionRuntime

        class _PingTool(Tool):
            name = "ping_tool"
            description = "ping"

            async def execute(self, **_kwargs) -> ToolResult:
                return ToolResult(ok=True, content='{"ok": true}')

        tool = _PingTool()
        seen_bind_calls: list[list[Any]] = []

        class _SpyLLM:
            def bind_tools(self, tools, **_kw):
                seen_bind_calls.append(list(tools))
                return self

            async def astream(self, messages, **_kw):
                has_tool_msg = any(getattr(m, "type", "") == "tool" for m in messages)
                if not has_tool_msg:
                    yield AssistantMessageChunk(
                        content="",
                        tool_call_chunks=[{"id": "tc1", "name": "ping_tool", "args": "{}", "index": 0}],
                    )
                else:
                    # Simulate model returning empty text on closing step
                    yield AssistantMessageChunk(content="")

        registry = SimpleNamespace(
            list_tools=lambda: [tool],
            visible_tool_names=lambda: ["ping_tool"],
            exposure_state=None,
            execute=lambda call, **kw: ToolExecutionRuntime().invoke(call, tool, ["ping_tool"], **kw),
        )
        loop = MojingSessionLoop(llm=_SpyLLM(), tool_registry=registry, max_iterations=2)
        events = [ev async for ev in loop.run("hi", persist_user_input=False)]
        self.assertEqual(seen_bind_calls[-1], [])
        self.assertTrue(any(isinstance(ev, ErrorEvent) and ev.message == "EMPTY_CLOSING_RESPONSE" for ev in events))

    async def test_ainvoke_propagates_usage_metadata_from_stream_completed(self) -> None:
        from types import SimpleNamespace

        chat_model = VolcengineChatModel(config=VolcengineConfig(api_key="test", model="test-model"))

        async def _fake_prepare(*args, **kwargs):
            return {"model": "test-model", "input": [], "stream": True}

        async def _fake_stream_create(**kwargs):
            async def _gen():
                yield SimpleNamespace(type="response.output_text.delta", delta="ok")
                yield SimpleNamespace(
                    type="response.completed",
                    response=SimpleNamespace(
                        usage=SimpleNamespace(
                            input_tokens=120,
                            output_tokens=30,
                            input_tokens_details=SimpleNamespace(cached_tokens=80),
                        )
                    ),
                )
            return _gen()

        chat_model._prepare_request = _fake_prepare  # type: ignore[method-assign]
        chat_model._client = SimpleNamespace(
            responses=SimpleNamespace(create=_fake_stream_create)
        )
        res = await chat_model.ainvoke([UserMessage(content="hi")])
        self.assertEqual(res.content, "ok")
        self.assertEqual(
            res.usage_metadata,
            {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150, "cached_tokens": 80},
        )


class ConversationGraphAndRollbackTest(unittest.IsolatedAsyncioTestCase):
    async def test_pre_router_routes_weather_and_chat_and_hard(self) -> None:
        from Mojing.runtime.session_loop import MojingSessionLoop

        loop = MojingSessionLoop(llm=None, tool_registry=None)
        container = SimpleNamespace(
            lite_llm=SimpleNamespace(),
            llm=SimpleNamespace(),
            db=None,
        )
        w = await route_main_turn(
            message="上海今天天气",
            loop=loop,
            container=container,
            tenant_key="u1",
            session_key="main:u1",
        )
        self.assertEqual(w.lane, "standard")
        c_dec = await route_main_turn(
            message="你好呀",
            loop=loop,
            container=container,
            tenant_key="u1",
            session_key="main:u1",
            forced_lane=RouteLane.CHAT,
        )
        self.assertEqual(c_dec.lane, "chat")
        h_dec = await route_main_turn(
            message="帮我入柜",
            loop=loop,
            container=container,
            tenant_key="u1",
            session_key="main:u1",
            forced_lane=RouteLane.HARD,
        )
        self.assertEqual(h_dec.lane, "hard")

    async def test_barge_in_rolls_back_checkpoint_and_aborts_side_effects(self) -> None:
        from Mojing.runtime.session_loop import MojingSessionLoop

        sessions = MagicMock()
        sessions.get_lock.return_value = asyncio.Lock()
        loop = MojingSessionLoop(llm=None, tool_registry=None, max_iterations=4)
        sessions.get_or_create = AsyncMock(return_value=loop)
        sessions.maybe_compress = AsyncMock()
        sessions.save_turn = AsyncMock(return_value=True)
        sessions.set_turn_context = MagicMock()

        async def _ok_astream(self_model, messages, **kwargs):
            yield AssistantMessageChunk(content="我在。")

        fake_redis = SimpleNamespace(set=AsyncMock(return_value=True), eval=AsyncMock(return_value=1))
        container = SimpleNamespace(
            sessions=sessions,
            subagent_store=None,
            simple_knowledge_runner=None,
            simple_action_runner=None,
            runtime=None,
            db=None,
            redis_client=fake_redis,
        )

        q1: asyncio.Queue = asyncio.Queue()
        with patch.dict("os.environ", {"VOLCENGINE_API_KEY": "test-key"}), patch.object(VolcengineChatModel, "astream", _ok_astream):
            await _run_turn(
                container,
                session_key="s_rb",
                tenant_key="u1",
                message="在吗",
                queue=q1,
                on_text=lambda t: ("t", t),
                on_done=lambda: ("d", None),
                on_error=lambda e: ("e", e),
            )
        self.assertEqual(len(loop.messages), 2)

        # Simulate interrupted turn 2: interrupt_event set mid-stream
        interrupt_event = asyncio.Event()

        async def _interrupted_astream(self_model, messages, **kwargs):
            yield AssistantMessageChunk(content="半截回复")
            interrupt_event.set()
            raise asyncio.CancelledError

        q2: asyncio.Queue = asyncio.Queue()
        with patch.dict("os.environ", {"VOLCENGINE_API_KEY": "test-key"}), patch.object(VolcengineChatModel, "astream", _interrupted_astream):
            with self.assertRaises(asyncio.CancelledError):
                await _run_turn(
                    container,
                    session_key="s_rb",
                    tenant_key="u1",
                    message="你好",
                    queue=q2,
                    on_text=lambda t: ("t", t),
                    on_done=lambda: ("d", None),
                    on_error=lambda e: ("e", e),
                    interrupt_event=interrupt_event,
                )

        self.assertEqual(len(loop.messages), 2)  # Only turn 1 messages remain

    async def test_confirm_skincare_cabinet_stages_in_side_effect_buffer(self) -> None:
        repo = MagicMock()
        repo.get = AsyncMock(return_value={"id": 42, "in_cabinet": 0, "brand": "B", "product_name": "P"})
        repo.mark_in_cabinet = AsyncMock(return_value={"id": 42, "in_cabinet": 1})

        buf = SideEffectBuffer()
        tool = MutateSkincareCabinetTool(cabinet_repo=repo)

        res = await tool.execute(
            action="confirm_record",
            product_id="42",
            usage_status="using",
            tenant_key="u1",
            side_effect_buffer=buf,
        )
        self.assertTrue(res.ok)
        # Not yet committed to DB while turn is in-flight
        repo.mark_in_cabinet.assert_not_awaited()
        self.assertEqual(buf.staged_count, 1)

        # Abort -> never written
        await buf.abort_all()
        repo.mark_in_cabinet.assert_not_awaited()

        # Stage again and commit -> written once
        await tool.execute(
            action="confirm_record",
            product_id="42",
            usage_status="using",
            tenant_key="u1",
            side_effect_buffer=buf,
        )
        await buf.commit_all()
        repo.mark_in_cabinet.assert_awaited_once_with(product_id=42, user_id="u1", usage_status="using")

    async def test_loadtest_mock_prefix_and_header_do_not_bypass_llm(self) -> None:
        from Mojing.runtime.session_loop import MojingSessionLoop

        sessions = MagicMock()
        sessions.get_lock.return_value = asyncio.Lock()
        loop = MojingSessionLoop(llm=None, tool_registry=None, max_iterations=4)
        sessions.get_or_create = AsyncMock(return_value=loop)
        sessions.maybe_compress = AsyncMock()
        sessions.save_turn = AsyncMock(return_value=True)
        sessions.set_turn_context = MagicMock()

        seen_user_messages: list[str] = []

        async def _ok_inner_astream(self_model, messages, **kwargs):
            del self_model, kwargs
            last = str(messages[-1].content)
            seen_user_messages.append(last)
            if "你是对话路由器" in last:
                yield AssistantMessageChunk(content="hard")
                return
            yield AssistantMessageChunk(content="我在。")

        fake_redis = SimpleNamespace(set=AsyncMock(return_value=True), eval=AsyncMock(return_value=1))
        container = SimpleNamespace(
            sessions=sessions,
            subagent_store=None,
            simple_knowledge_runner=None,
            simple_action_runner=None,
            runtime=None,
            db=None,
            redis_client=fake_redis,
            chat_model=VolcengineChatModel(config=VolcengineConfig(api_key="test-key", model="test-model")),
        )

        q: asyncio.Queue = asyncio.Queue()
        with (
            patch.dict("os.environ", {"VOLCENGINE_API_KEY": "test-key", "MOJING_LOADTEST_MOCK_LLM": "1"}),
            patch.object(VolcengineChatModel, "astream", _ok_inner_astream),
        ):
            await _run_turn(
                container,
                session_key="s_no_mock",
                tenant_key="u1",
                message="[LOADTEST_MOCK_LLM] 在吗",
                queue=q,
                on_text=lambda t: ("t", t),
                on_done=lambda: ("d", None),
                on_error=lambda e: ("e", e),
            )

        items = []
        while not q.empty():
            item = q.get_nowait()
            if isinstance(item, tuple):
                items.append(item)
        text = "".join(val for kind, val in items if kind == "t")
        self.assertEqual(text, "我在。")
        self.assertNotIn("已收到您的护肤咨询", text)
        self.assertIn("[LOADTEST_MOCK_LLM] 在吗", seen_user_messages)

        from starlette.requests import Request
        from Mojing.api.routes.chat import agent_ingress

        captured: dict[str, str] = {}

        async def _fake_submit(ingress, ctx_arg, sse_headers=None):
            del ingress, sse_headers
            captured["message"] = str(ctx_arg["message"])
            return SimpleNamespace(status_code=200)

        app_state = SimpleNamespace(
            container=SimpleNamespace(
                db=None,
                main_agent=None,
                main_session_ingress=MagicMock(),
            ),
        )
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/agent/ingress",
            "headers": [(b"x-loadtest-mock-llm", b"1"), (b"content-type", b"application/json")],
            "app": SimpleNamespace(state=app_state),
        }

        async def _receive():
            return {
                "type": "http.request",
                "body": '{"message":"在吗","tenant_key":"u1","session_key":"s_no_mock"}'.encode("utf-8"),
                "more_body": False,
            }

        req = Request(scope, _receive)
        with patch("Mojing.api.routes.chat.submit_mojing_user_ingress", _fake_submit):
            await agent_ingress(req)
        self.assertEqual(captured.get("message"), "在吗")

    async def test_chat_lane_uses_soul_md_and_user_md_without_telemetry_name_error(self) -> None:
        from Mojing.agent.turn_orchestrator import _run_chat_lane

        seen_system_prompts: list[str] = []

        async def _fake_mini_astream(msgs, **_kw):
            seen_system_prompts.append(str(msgs[0].content))
            yield AssistantMessageChunk(content="早安呀。")

        fake_mini = SimpleNamespace(astream=_fake_mini_astream)
        fake_doc_repo = SimpleNamespace(
            get=AsyncMock(return_value="## 过敏原与禁忌\n- 确认对高浓度酒精过敏\n")
        )
        container = SimpleNamespace(
            document_repo=fake_doc_repo,
            lite_llm=fake_mini,
            llm=fake_mini,
        )
        loop = SimpleNamespace(messages=[], tenant_key="u-chat-1")
        reply_parts: list[str] = []
        done_texts: list[str] = []

        async def _on_token(t: str) -> None:
            reply_parts.append(t)

        async def _flush() -> None:
            return None

        with patch("Mojing.agent.turn_orchestrator._resolve_mini_chat_model", return_value=fake_mini):
            await _run_chat_lane(
                message="早安",
                tenant_key="u-chat-1",
                turn_ctx={
                    "container": container,
                    "loop": loop,
                    "media": [],
                    "on_lane_token": _on_token,
                    "flush_safety_gate": _flush,
                    "reply_parts": reply_parts,
                    "prompt_surface": "app",
                    "mark_simple_done": lambda t: done_texts.append(t),
                },
            )

        self.assertEqual(done_texts, ["早安呀。"])
        self.assertEqual(len(seen_system_prompts), 1)
        self.assertIn("Soul", seen_system_prompts[0])
        self.assertIn("高浓度酒精过敏", seen_system_prompts[0])
        self.assertNotIn("面向所有用户，不要使用姐妹", seen_system_prompts[0])
