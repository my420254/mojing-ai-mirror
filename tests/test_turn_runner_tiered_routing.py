"""Integration unit tests for turn_runner tiered 4-lane intent routing."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from simpleclaw.core.events import DoneEvent, TextEvent
from Mojing.api.turn_runner import _run_turn


class TurnRunnerTieredRoutingTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()
        self.mock_sessions = MagicMock()
        self.mock_lock = asyncio.Lock()
        self.mock_sessions.get_lock.return_value = self.mock_lock

        self.mock_loop = MagicMock()
        self.mock_loop.messages = []
        self.mock_loop.history_offset = 0
        self.mock_loop.consolidated_from = 0
        self.mock_loop.absolute_message_count = 0
        self.mock_loop.messages_since_absolute.return_value = []
        self.mock_loop.local_index_for_absolute.return_value = 0

        async def _get_or_create(*args, **kwargs):
            return self.mock_loop

        self.mock_sessions.get_or_create.side_effect = _get_or_create
        self.mock_sessions.maybe_compress = AsyncMock()
        self.mock_sessions.save_turn = AsyncMock()
        self.mock_sessions.set_turn_context = MagicMock()

        self.mock_first_token_agent = AsyncMock()
        self.mock_first_token_agent.config = SimpleNamespace(model="doubao-seed-2-0-mini-260428")
        self.mock_first_token_agent.timeout_s = 2.0

        self.mock_knowledge_runner = AsyncMock()
        self.mock_action_runner = AsyncMock()

        self.container = SimpleNamespace(
            subagent_store=None,
            sessions=self.mock_sessions,
            first_token_agent=self.mock_first_token_agent,
            simple_knowledge_runner=self.mock_knowledge_runner,
            simple_action_runner=self.mock_action_runner,
            runtime=None,
            completion_event_repo=None,
            hardware_dialogue_mq_publisher=None,
        )

        self.on_text = lambda t: ("text", t)
        self.on_done = lambda: ("done",)
        self.on_error = lambda err: ("error", err)

    async def test_chat_lane_bypasses_pro_loop(self) -> None:
        """'在吗' routes to CHAT and calls first_token_agent, never calls loop.run."""
        async def _gen_stream(*args, on_token=None, **kwargs):
            if on_token:
                await on_token("我在呢，有什么可以帮你？")
            return SimpleNamespace(text="我在呢，有什么可以帮你？")

        self.mock_first_token_agent.generate_stream.side_effect = _gen_stream

        with patch.object(self.mock_loop, "run") as mock_run:
            await _run_turn(
                self.container,
                session_key="main:123",
                tenant_key="user_1",
                message="在吗",
                queue=self.queue,
                on_text=self.on_text,
                on_done=self.on_done,
                on_error=self.on_error,
                prompt_surface="device",
            )
            mock_run.assert_not_called()
            self.mock_first_token_agent.generate_stream.assert_called_once()
            self.assertEqual(len(self.mock_loop.messages), 2)
            self.assertIn("在吗", self.mock_loop.messages[0].content)
            self.assertIn("我在呢", self.mock_loop.messages[1].content)

    async def test_knowledge_lane_bypasses_pro_loop(self) -> None:
        """'早上要涂防晒吗' routes to KNOWLEDGE, calls simple_knowledge_runner, never calls loop.run."""
        self.mock_knowledge_runner.run.return_value = ("早上出门建议涂抹防晒霜防紫外线。", False)

        with patch.object(self.mock_loop, "run") as mock_run:
            await _run_turn(
                self.container,
                session_key="main:123",
                tenant_key="user_1",
                message="早上要涂防晒吗",
                queue=self.queue,
                on_text=self.on_text,
                on_done=self.on_done,
                on_error=self.on_error,
                prompt_surface="device",
            )
            mock_run.assert_not_called()
            self.mock_knowledge_runner.run.assert_called_once()
            self.assertEqual(len(self.mock_loop.messages), 2)
            self.assertIn("防晒", self.mock_loop.messages[1].content)

    async def test_action_lane_bypasses_pro_loop(self) -> None:
        """'把灯调成护肤光' routes to ACTION, calls simple_action_runner, never calls loop.run."""
        self.mock_action_runner.run.return_value = ("已经为您切换为护肤光。", False)

        with patch.object(self.mock_loop, "run") as mock_run:
            await _run_turn(
                self.container,
                session_key="main:123",
                tenant_key="user_1",
                message="把灯调成护肤光",
                queue=self.queue,
                on_text=self.on_text,
                on_done=self.on_done,
                on_error=self.on_error,
                prompt_surface="device",
            )
            mock_run.assert_not_called()
            self.mock_action_runner.run.assert_called_once()

    async def test_hard_lane_calls_pro_loop(self) -> None:
        """'查一下我柜子里有什么' routes to HARD and calls loop.run."""
        async def _loop_run(*args, **kwargs):
            yield TextEvent("您的柜子里有特护霜。")
            yield DoneEvent()

        self.mock_loop.run.side_effect = _loop_run

        await _run_turn(
            self.container,
            session_key="main:123",
            tenant_key="user_1",
            message="查一下我柜子里有什么",
            queue=self.queue,
            on_text=self.on_text,
            on_done=self.on_done,
            on_error=self.on_error,
            prompt_surface="device",
        )
        self.mock_loop.run.assert_called_once()
        self.mock_knowledge_runner.run.assert_not_called()
        self.mock_action_runner.run.assert_not_called()

    async def test_knowledge_escalation_falls_through_to_pro_loop(self) -> None:
        """If knowledge runner returns needs_escalation=True, falls through to loop.run."""
        self.mock_knowledge_runner.run.return_value = ("", True)

        async def _loop_run(*args, **kwargs):
            yield TextEvent("升级到主模型为您处理。")
            yield DoneEvent()

        self.mock_loop.run.side_effect = _loop_run

        await _run_turn(
            self.container,
            session_key="main:123",
            tenant_key="user_1",
            message="这个成分适合我的皮肤吗？查查柜子",
            queue=self.queue,
            on_text=self.on_text,
            on_done=self.on_done,
            on_error=self.on_error,
            prompt_surface="device",
        )
        self.mock_loop.run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
