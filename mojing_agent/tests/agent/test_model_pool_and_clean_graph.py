"""Task 4 TDD tests: Container-level LLM connection pool reuse & clean _node_hard guardrails."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from Mojing.llm.messages import AssistantMessage, SystemMessage

from Mojing.agent.router import RouteLane, classify_turn_intent_with_context


@pytest.mark.asyncio
async def test_unhobbling_chat_and_standard_turns_run_full_agent_loop_with_lite_llm():
    from Mojing.agent.turn_orchestrator import run_self_hosted_main_turn
    from Mojing.runtime.session_loop import DoneEvent, TextEvent

    seen_llms: list[object] = []

    class _FakeLoop:
        messages: list[object] = []
        tool_registry = None

        async def run(self, message, **kwargs):
            seen_llms.append(kwargs.get("llm"))
            yield TextEvent(token="我在呀")
            yield DoneEvent(result="我在呀")

    lite_obj = object()
    pro_obj = object()
    container = SimpleNamespace(lite_llm=lite_obj, llm=pro_obj)

    async def _noop(*_a, **_kw):
        return None

    for forced in (RouteLane.CHAT, RouteLane.STANDARD, RouteLane.HARD):
        reply_parts: list[str] = []
        await run_self_hosted_main_turn(
            message="早安",
            tenant_key="u-test",
            session_key="s-test",
            turn_ctx={
                "container": container,
                "loop": _FakeLoop(),
                "forced_lane": forced,
                "on_lane_token": lambda t, rp=reply_parts: _noop(rp.append(t)),
                "flush_safety_gate": _noop,
                "reply_parts": reply_parts,
                "tool_result_events": [],
                "mark_simple_done": lambda _t: None,
            },
        )
    assert seen_llms == [lite_obj, lite_obj, pro_obj]


@pytest.mark.asyncio
async def test_router_zero_llm_overhead_and_routes_knowledge_to_standard():
    with patch("Mojing.llm.volcengine_chat_model.VolcengineChatModel") as ctor:
        lane = await classify_turn_intent_with_context(
            "烟酰胺和维生素C的护肤原理解释一下",
            recent_history=[],
        )
    assert lane == RouteLane.STANDARD
    ctor.assert_not_called()

