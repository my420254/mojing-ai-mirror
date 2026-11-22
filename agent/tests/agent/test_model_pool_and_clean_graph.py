"""Task 4 TDD tests: Container-level LLM connection pool reuse & clean _node_hard guardrails."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from Mojing.llm.messages import AssistantMessage, SystemMessage

from Mojing.agent.router import RouteLane, classify_turn_intent_with_context


def test_resolve_mini_chat_model_reuses_container_singleton():
    from Mojing.agent.turn_orchestrator import _resolve_mini_chat_model
    from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig

    container = SimpleNamespace()
    fallback = VolcengineChatModel(
        config=VolcengineConfig(
            model="doubao-seed-2-0-pro",
            api_key="test-key",
            api_base="https://ark.cn-beijing.volces.com/api/v3",
        )
    )

    m1 = _resolve_mini_chat_model(container, fallback_chat_model=fallback)
    m2 = _resolve_mini_chat_model(container, fallback_chat_model=fallback)
    assert m1 is m2
    assert getattr(container, "_langgraph_mini_chat_model", None) is m1


@pytest.mark.asyncio
async def test_router_reuses_injected_or_cached_mini_llm_without_per_turn_instantiation():
    fake_llm = MagicMock()
    fake_llm.ainvoke = AsyncMock(return_value=AssistantMessage(content="knowledge"))

    with patch("Mojing.llm.volcengine_chat_model.VolcengineChatModel") as ctor:
        lane = await classify_turn_intent_with_context(
            "烟酰胺和维生素C的护肤原理解释一下",
            recent_history=[],
            mini_llm=fake_llm,
        )
    assert lane == RouteLane.KNOWLEDGE
    ctor.assert_not_called()
    fake_llm.ainvoke.assert_awaited_once()

