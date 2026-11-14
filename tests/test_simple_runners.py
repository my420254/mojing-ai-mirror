"""Unit tests for SimpleKnowledgeRunner and SimpleActionRunner."""

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from simpleclaw.core.events import DoneEvent
from simpleclaw.core.messages import AssistantMessage, ToolCall
from simpleclaw.llm.chunks import TextChunk
from simpleclaw.tools.registry import ToolRegistry
from simpleclaw.core.loop import ReactLoop
from Mojing.agent.simple_knowledge import SimpleKnowledgeRunner
from Mojing.agent.simple_action import SimpleActionRunner


class SimpleKnowledgeRunnerTest(unittest.IsolatedAsyncioTestCase):
    async def test_normal_knowledge_response(self) -> None:
        mock_llm = AsyncMock()

        async def _mock_stream(*args, **kwargs):
            yield TextChunk("早上一定要涂防晒霜，")
            yield TextChunk("能有效抵御紫外线。")

        mock_llm.stream = _mock_stream
        runner = SimpleKnowledgeRunner(llm=mock_llm)

        tokens = []
        async def _on_token(t: str) -> None:
            tokens.append(t)

        reply, needs_esc = await runner.run(
            "早上要涂防晒吗？",
            history=[],
            tenant_key="t1",
            session_key="s1",
            on_token=_on_token,
        )

        self.assertFalse(needs_esc)
        self.assertIn("早上一定要涂防晒霜", reply)
        self.assertEqual("".join(tokens), reply)

    async def test_escalation_detection(self) -> None:
        mock_llm = AsyncMock()

        async def _mock_stream(*args, **kwargs):
            yield TextChunk("这个我不太确定，我帮你查一下柜子看有没有合适的面霜。")

        mock_llm.stream = _mock_stream
        runner = SimpleKnowledgeRunner(llm=mock_llm)

        reply, needs_esc = await runner.run(
            "有适合我的面霜吗？",
            history=[],
            tenant_key="t1",
            session_key="s1",
        )

        self.assertTrue(needs_esc)


class SimpleActionRunnerTest(unittest.IsolatedAsyncioTestCase):
    async def test_capture_photo_gate_blocks_and_escalates(self) -> None:
        mock_llm = AsyncMock()
        runner = SimpleActionRunner(llm=mock_llm)

        # Mock source_loop
        source_loop = AsyncMock(spec=ReactLoop)
        source_loop.tool_registry = ToolRegistry()
        source_loop.messages = []

        # 1. 直接测试门禁钩子
        from Mojing.agent.simple_action import _CapturePhotoGateHook
        from simpleclaw.harness.lifecycle import ToolInvocationContext

        gate = _CapturePhotoGateHook()
        ctx = ToolInvocationContext(
            call=ToolCall("c1", "device_command", {"command": "capture_photo"}),
            tool=None,
            tool_name="device_command",
            params={"command": "capture_photo"},
        )
        decision = await gate.before_tool(ctx)
        self.assertIsNotNone(decision)
        self.assertFalse(decision.allowed)
        self.assertTrue(gate.triggered)

        # 2. 测试 runner 检测到非法动作升级
        with patch("Mojing.agent.simple_action.ReactLoop.run") as mock_run:
            async def _events(*args, **kwargs):
                yield DoneEvent()
            mock_run.side_effect = _events

            # Mock ReactLoop 内部捕获的消息
            with patch("Mojing.agent.simple_action.ReactLoop") as mock_loop_cls:
                instance = MagicMock()
                instance.tool_registry = ToolRegistry()
                instance.messages = []
                async def _events_with_msg(*args, **kwargs):
                    instance.messages.append(
                        AssistantMessage("", [ToolCall("c1", "device_command", {"command": "capture_photo"})])
                    )
                    yield DoneEvent()
                instance.run = _events_with_msg
                mock_loop_cls.return_value = instance

                reply, needs_esc = await runner.run(
                    "给我拍张照",
                    source_loop=source_loop,
                    tenant_key="t1",
                    session_key="s1",
                )

                self.assertTrue(needs_esc)
                self.assertEqual(reply, "")


if __name__ == "__main__":
    unittest.main()
