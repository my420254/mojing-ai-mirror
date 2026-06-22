from __future__ import annotations

import sys
import types
import unittest

sys.modules.setdefault("yaml", types.SimpleNamespace(
    safe_load=lambda *_args, **_kwargs: {},
    safe_dump=lambda *_args, **_kwargs: "",
))
sys.modules.setdefault("loguru", types.SimpleNamespace(logger=types.SimpleNamespace(
    info=lambda *_, **__: None,
    debug=lambda *_, **__: None,
    warning=lambda *_, **__: None,
    error=lambda *_, **__: None,
    exception=lambda *_, **__: None,
)))
sys.modules.setdefault("httpx", types.SimpleNamespace(AsyncClient=object))

from simpleclaw.core.messages import AssistantMessage, UserMessage
from simpleclaw.llm.chunks import TextChunk
from simpleclaw.runtime.system_activation import SystemActivationRequest
from simpleclaw.sdk import AgentDefinition, AgentRuntimeBuilder


class FakeLLM:
    def __init__(self, replies: list[str]) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict]] = []

    async def stream_with_retry(self, messages, tools=None, **_kwargs):
        self.calls.append(list(messages))
        reply = self.replies.pop(0) if self.replies else "ok"
        yield TextChunk(reply)


class FailingLLM:
    async def stream_with_retry(self, messages, tools=None, **_kwargs):
        del messages, tools
        if False:
            yield TextChunk("")
        raise RuntimeError("llm exploded")


class SDKSessionRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_submit_user_message_runs_default_turn_and_persists_history(self) -> None:
        llm = FakeLLM(["hello back"])
        runtime = AgentRuntimeBuilder().add_agent(
            AgentDefinition(
                name="demo",
                llm=llm,
                stable_sections=["You are a concise test agent."],
            )
        ).build()
        session = runtime.session(agent="demo", tenant_key="tenant-1", session_key="main:tenant-1")

        result = await session.submit_user_message("hello")
        stored = await runtime.ingress_queue.store.get(result.ingress_id)
        snapshot = await runtime.stores.session_history_store.load_messages(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
        )

        self.assertIsNotNone(runtime.scheduler)
        self.assertEqual(result.status, "delivered")
        self.assertEqual(result.reply_text, "hello back")
        self.assertEqual(len(result.message_delta), 2)
        self.assertEqual(stored.status, "delivered")  # type: ignore[union-attr]
        self.assertEqual(len(snapshot.messages), 2)
        self.assertIsInstance(snapshot.messages[0], UserMessage)
        self.assertEqual(snapshot.messages[0].content, "hello")
        self.assertIsInstance(snapshot.messages[1], AssistantMessage)
        self.assertEqual(snapshot.messages[1].content, "hello back")

    async def test_system_activation_uses_same_ingress_scheduler_path(self) -> None:
        runtime = AgentRuntimeBuilder().add_agent(
            AgentDefinition(
                name="demo",
                llm=FakeLLM(["activation handled"]),
                stable_sections=["You are a concise test agent."],
            )
        ).build()
        session = runtime.session(agent="demo", tenant_key="tenant-1", session_key="main:tenant-1")
        request = SystemActivationRequest(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
            activation_kind="test_activation",
            summary="test activation",
            reminder_text="Please handle the background update.",
        )

        result = await session.submit_system_activation(request)
        stored = await runtime.ingress_queue.store.get(result.ingress_id)
        snapshot = await runtime.stores.session_history_store.load_messages(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
        )

        self.assertEqual(result.status, "delivered")
        self.assertEqual(result.reply_text, "activation handled")
        self.assertEqual(len(result.message_delta), 2)
        self.assertEqual(stored.status, "delivered")  # type: ignore[union-attr]
        self.assertEqual(len(snapshot.messages), 2)
        self.assertIsInstance(snapshot.messages[0], UserMessage)
        self.assertEqual(snapshot.messages[0].content, "Please handle the background update.")
        self.assertEqual(snapshot.messages[1].content, "activation handled")

    async def test_best_effort_system_activation_returns_dropped_result_when_session_busy(self) -> None:
        runtime = AgentRuntimeBuilder().add_agent(
            AgentDefinition(
                name="demo",
                llm=FakeLLM(["should not run"]),
                stable_sections=["You are a concise test agent."],
            )
        ).build()
        session = runtime.session(agent="demo", tenant_key="tenant-1", session_key="main:tenant-1")
        self.assertIsNotNone(runtime.scheduler)
        await runtime.scheduler._set_busy("main:tenant-1", True)  # type: ignore[union-attr]
        request = SystemActivationRequest(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
            activation_kind="test_activation",
            summary="test activation",
            reminder_text="Please handle the background update.",
        )

        result = await session.submit_system_activation(request)
        stored = await runtime.ingress_queue.store.get(result.ingress_id)

        self.assertEqual(result.status, "dropped")
        self.assertEqual(result.message_delta, [])
        self.assertIsNone(result.error)
        self.assertEqual(stored.status, "dropped")  # type: ignore[union-attr]

        await runtime.scheduler._set_busy("main:tenant-1", False)  # type: ignore[union-attr]

    async def test_submit_user_message_returns_failed_result_when_executor_fails(self) -> None:
        runtime = AgentRuntimeBuilder().add_agent(
            AgentDefinition(
                name="demo",
                llm=FailingLLM(),
                stable_sections=["You are a concise test agent."],
            )
        ).build()
        session = runtime.session(agent="demo", tenant_key="tenant-1", session_key="main:tenant-1")

        result = await session.submit_user_message("hello")
        stored = await runtime.ingress_queue.store.get(result.ingress_id)
        snapshot = await runtime.stores.session_history_store.load_messages(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
        )

        self.assertEqual(result.status, "failed")
        self.assertIn("llm exploded", result.error or "")
        self.assertEqual(len(result.message_delta), 1)
        self.assertIsInstance(result.message_delta[0], UserMessage)
        self.assertEqual(stored.status, "failed")  # type: ignore[union-attr]
        self.assertEqual(len(snapshot.messages), 1)


if __name__ == "__main__":
    unittest.main()
