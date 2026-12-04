from __future__ import annotations

import asyncio
from types import SimpleNamespace


def test_followup_turns_always_go_through_llm_context_without_hardcoded_hijack() -> None:
    from Mojing.agent.turn_orchestrator import run_self_hosted_main_turn
    from Mojing.llm.messages import AssistantMessage, UserMessage
    from Mojing.runtime.session_loop import DoneEvent, TextEvent

    loop_calls: list[str] = []

    class _FakeLoop:
        def __init__(self) -> None:
            self.llm = object()
            self.tool_registry = None
            self.context_builder = None
            self.messages = [
                UserMessage(content="北京今天天气怎么样"),
                AssistantMessage(content="北京今天晴，气温-1~10℃。"),
                UserMessage(content="今天的护肤策略怎么安排"),
                AssistantMessage(content="今天白天做好温和洁面、保湿和防晒即可。"),
            ]

        async def run(self, message: str, **_kwargs: object):
            loop_calls.append(message)
            reply = f"结合上下文回答：{message}"
            yield TextEvent(token=reply)
            yield DoneEvent(result=reply)

    for followup in ("明儿呢？", "明天呢"):
        tokens: list[str] = []
        done: list[str] = []

        async def _on_tok(tok: str) -> None:
            tokens.append(tok)

        async def _noop() -> None:
            return None

        loop = _FakeLoop()
        turn_ctx = {
            "container": SimpleNamespace(llm=object(), lite_llm=object(), mini_llm=object()),
            "loop": loop,
            "media": [],
            "on_lane_token": _on_tok,
            "flush_safety_gate": _noop,
            "reply_parts": tokens,
            "tool_result_events": [],
            "mark_simple_done": lambda txt: done.append(txt),
            "forced_lane": "standard",
            "obs_meta": {},
        }
        asyncio.run(
            run_self_hosted_main_turn(
                message=followup,
                tenant_key="u-test",
                session_key="main:u-test",
                turn_ctx=turn_ctx,
            )
        )
        assert done == [f"结合上下文回答：{followup}"]

    assert loop_calls == ["明儿呢？", "明天呢"]
