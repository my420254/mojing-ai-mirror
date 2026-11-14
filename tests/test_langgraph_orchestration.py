"""Tests for LangGraph 8-node orchestration, VolcengineChatModel, and barge-in rollback."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from simpleclaw.llm.base import LLMProvider
from simpleclaw.llm.chunks import TextChunk, ToolCallChunk as SimpleToolCallChunk
from simpleclaw.llm.config import VolcengineConfig
from simpleclaw.runtime.items import RuntimeFunctionCallItem, RuntimeFunctionOutputItem, RuntimeMessageItem
from simpleclaw.runtime.side_effects import SideEffectBuffer

from Mojing.agent.conversation_graph import (
    build_conversation_graph,
    rollback_to_checkpoint,
    snapshot_pre_turn_checkpoint,
)
from Mojing.agent.volcengine_chat_model import (
    VolcengineChatModel,
    langchain_messages_to_runtime_items,
)
from Mojing.api.turn_runner import _run_turn
from Mojing.tools.skincare_cabinet import ConfirmSkincareCabinetRecordTool


class _FakeVolcengineProvider(LLMProvider):
    def __init__(self) -> None:
        super().__init__(VolcengineConfig(api_key="test"))
        self.seen_messages = None
        self.seen_tools = None

    async def stream(self, messages, tools=None, *, max_tokens=None, temperature=None, tool_choice=None):
        del max_tokens, temperature, tool_choice
        self.seen_messages = list(messages)
        self.seen_tools = tools
        yield TextChunk("你好")
        yield SimpleToolCallChunk(id="call_1", name="query_weather", arguments='{"location":"上海"}')


class VolcengineChatModelTest(unittest.IsolatedAsyncioTestCase):
    async def test_preserves_prefix_cache_metadata_and_streams_chunks(self) -> None:
        provider = _FakeVolcengineProvider()
        chat_model = VolcengineChatModel(llm=provider).bind_tools(
            [{"type": "function", "function": {"name": "query_weather", "parameters": {"type": "object"}}}]
        )
        msgs = [
            SystemMessage(
                content="full",
                additional_kwargs={
                    "cache_tenant_key": "t1",
                    "cache_stable_prefix": "stable-prefix",
                    "cache_dynamic_tail": "dynamic-tail",
                },
            ),
            HumanMessage(content="上海天气"),
            AIMessage(content="", tool_calls=[{"id": "c0", "name": "ping", "args": {"x": 1}}]),
            ToolMessage(content="pong", tool_call_id="c0"),
        ]
        runtime_items = langchain_messages_to_runtime_items(msgs)
        self.assertIsInstance(runtime_items[0], RuntimeMessageItem)
        self.assertEqual(runtime_items[0].metadata["cache_stable_prefix"], "stable-prefix")
        self.assertIsInstance(runtime_items[2], RuntimeFunctionCallItem)
        self.assertIsInstance(runtime_items[3], RuntimeFunctionOutputItem)

        res = await chat_model.ainvoke(msgs)
        self.assertEqual(res.content, "你好")
        self.assertEqual(len(res.tool_calls), 1)
        self.assertEqual(res.tool_calls[0]["name"], "query_weather")
        self.assertEqual(res.tool_calls[0]["args"], {"location": "上海"})
        self.assertIsNotNone(provider.seen_tools)


class ConversationGraphAndRollbackTest(unittest.IsolatedAsyncioTestCase):
    def test_graph_has_8_expected_nodes(self) -> None:
        graph = build_conversation_graph(checkpointer=InMemorySaver())
        node_names = set(graph.get_graph().nodes.keys()) - {"__start__", "__end__"}
        self.assertEqual(
            node_names,
            {"router", "recall", "chat", "knowledge", "action", "action_tools", "pro", "pro_tools"},
        )

    async def test_barge_in_rolls_back_checkpoint_and_aborts_side_effects(self) -> None:
        checkpointer = InMemorySaver()
        sessions = MagicMock()
        sessions.get_lock.return_value = asyncio.Lock()
        loop = MagicMock()
        loop.messages = []
        loop.history_offset = 0
        loop.consolidated_from = 0
        loop.absolute_message_count = 0
        loop.messages_since_absolute.return_value = []
        loop.local_index_for_absolute.return_value = 0
        sessions.get_or_create = AsyncMock(return_value=loop)
        sessions.maybe_compress = AsyncMock()
        sessions.save_turn = AsyncMock(return_value=True)
        sessions.set_turn_context = MagicMock()

        first_token_agent = AsyncMock()
        first_token_agent.config = SimpleNamespace(model="mini")
        first_token_agent.timeout_s = 2.0

        async def _ok_chat(**kwargs):
            await kwargs["on_token"]("我在。")
            return "我在。"

        first_token_agent.generate_stream.side_effect = _ok_chat

        container = SimpleNamespace(
            sessions=sessions,
            subagent_store=None,
            first_token_agent=first_token_agent,
            simple_knowledge_runner=None,
            simple_action_runner=None,
            runtime=None,
            db=None,
            langgraph_checkpointer=checkpointer,
        )

        q1: asyncio.Queue = asyncio.Queue()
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
        cp_after_turn1 = await snapshot_pre_turn_checkpoint(checkpointer, "s_rb")
        self.assertIsNotNone(cp_after_turn1)

        # Simulate interrupted turn 2: interrupt_event set mid-stream
        interrupt_event = asyncio.Event()

        async def _interrupted_chat(**kwargs):
            await kwargs["on_token"]("半截回复")
            interrupt_event.set()
            raise asyncio.CancelledError

        first_token_agent.generate_stream.side_effect = _interrupted_chat
        q2: asyncio.Queue = asyncio.Queue()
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

        cp_after_rollback = await snapshot_pre_turn_checkpoint(checkpointer, "s_rb")
        self.assertEqual(cp_after_rollback.checkpoint["id"], cp_after_turn1.checkpoint["id"])
        self.assertEqual(len(loop.messages), 2)  # Only turn 1 messages remain

    async def test_confirm_skincare_cabinet_stages_in_side_effect_buffer(self) -> None:
        repo = MagicMock()
        repo.get = AsyncMock(return_value={"id": 42, "in_cabinet": 0, "brand": "B", "product_name": "P"})
        repo.mark_in_cabinet = AsyncMock(return_value={"id": 42, "in_cabinet": 1})

        buf = SideEffectBuffer()
        tool = ConfirmSkincareCabinetRecordTool(cabinet_repo=repo)
        tool.set_context(tenant_key="u1", side_effect_buffer=buf)

        res = await tool.execute(product_id=42, usage_status="using")
        self.assertTrue(res.ok)
        # Not yet committed to DB while turn is in-flight
        repo.mark_in_cabinet.assert_not_awaited()
        self.assertEqual(buf.staged_count, 1)

        # Abort -> never written
        await buf.abort_all()
        repo.mark_in_cabinet.assert_not_awaited()

        # Stage again and commit -> written once
        await tool.execute(product_id=42, usage_status="using")
        await buf.commit_all()
        repo.mark_in_cabinet.assert_awaited_once_with(product_id=42, user_id="u1", usage_status="using")
