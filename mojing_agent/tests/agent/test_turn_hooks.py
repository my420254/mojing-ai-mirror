from __future__ import annotations

import asyncio
import unittest
from typing import Any

from Mojing.llm.messages import AssistantMessageChunk, SystemMessage, UserMessage
from Mojing.runtime.session_loop import DoneEvent, MojingSessionLoop, TextEvent
from Mojing.runtime.turn_hooks import (
    AcuteMedicalRedlineHook,
    BaseTurnHook,
    PiiInputMaskingHook,
    TurnBudgetGuardrailHook,
    TurnHookContext,
    default_turn_hooks,
)


class _RecordingLLM:
    def __init__(self, reply: str = "好的，了解。") -> None:
        self.reply = reply
        self.captured_messages: list[list[Any]] = []

    async def astream(self, messages: list[Any], **_: Any):
        self.captured_messages.append(list(messages))
        yield AssistantMessageChunk(content=self.reply)


class _RecordingHook(BaseTurnHook):
    def __init__(self) -> None:
        self.iterations: list[int] = []
        self.before_model_calls: int = 0

    def before_iteration(self, ctx: TurnHookContext) -> None:
        self.iterations.append(ctx.iteration)

    def before_model(self, ctx: TurnHookContext, messages: list[Any]) -> list[Any]:
        del ctx
        self.before_model_calls += 1
        return messages


class TurnHooksUnitTests(unittest.TestCase):
    def test_pii_input_masking_masks_id_and_bank_card_without_touching_normal_text(self) -> None:
        hook = PiiInputMaskingHook()
        ctx = TurnHookContext(message="", iteration=0, max_iterations=7)
        user_msg = UserMessage(
            content=(
                "我的身份证号是 11010119900101123X，银行卡 6222021234567890123，"
                "手机号 13800138000，平时用补水面霜。"
            )
        )
        sys_msg = SystemMessage(content="系统提示词 11010119900101123X")

        out = hook.before_model(ctx, [sys_msg, user_msg])

        self.assertEqual(out[0].content, "系统提示词 11010119900101123X")
        self.assertIn("[REDACTED_ID_CARD]", out[1].content)
        self.assertIn("[REDACTED_BANK_CARD]", out[1].content)
        self.assertNotIn("11010119900101123X", out[1].content)
        self.assertNotIn("6222021234567890123", out[1].content)
        # 默认不屏蔽手机号，避免误伤正常联系信息场景
        self.assertIn("13800138000", out[1].content)
        # 原消息对象未被原地修改
        self.assertIn("11010119900101123X", user_msg.content)

    def test_pii_input_masking_supports_multimodal_list_and_optional_phone_email(self) -> None:
        hook = PiiInputMaskingHook(mask_phone=True, mask_email=True)
        ctx = TurnHookContext(message="", iteration=0, max_iterations=7)
        user_msg = UserMessage(
            content=[
                {"type": "text", "text": "联系 13912345678 或 test@example.com"},
                {"type": "image_url", "image_url": {"url": "https://example.com/a.jpg"}},
            ]
        )

        out = hook.before_model(ctx, [user_msg])
        self.assertEqual(out[0].content[0]["text"], "联系 [REDACTED_PHONE] 或 [REDACTED_EMAIL]")
        self.assertEqual(out[0].content[1]["image_url"]["url"], "https://example.com/a.jpg")

    def test_acute_redline_and_budget_hooks_inject_expected_sections(self) -> None:
        ctx = TurnHookContext(
            message="脸上突然大面积红肿还流脓了",
            iteration=6,
            max_iterations=7,
            is_closing_step=True,
            over_turn_budget=True,
        )
        AcuteMedicalRedlineHook().before_iteration(ctx)
        TurnBudgetGuardrailHook().before_iteration(ctx)
        sources = [s.source for s in ctx.dynamic_sections]
        self.assertEqual(sources, ["acute_medical_redline", "react_closing_guardrail"])

    def test_session_loop_runs_default_and_custom_hooks_without_mutating_persisted_history(self) -> None:
        llm = _RecordingLLM("收到，建议先温和保湿。")
        custom_hook = _RecordingHook()
        hooks = [*default_turn_hooks(), custom_hook]
        loop = MojingSessionLoop(llm=llm, tool_registry=None, turn_hooks=hooks)

        async def _run() -> list[Any]:
            events: list[Any] = []
            async for ev in loop.run("我身份证 110101199202023456，脸上有点泛红"):
                events.append(ev)
            return events

        events = asyncio.run(_run())

        self.assertTrue(any(isinstance(e, TextEvent) for e in events))
        self.assertTrue(any(isinstance(e, DoneEvent) for e in events))
        self.assertEqual(custom_hook.iterations, [0])
        self.assertEqual(custom_hook.before_model_calls, 1)
        sent_user_msg = llm.captured_messages[0][-1]
        self.assertIn("[REDACTED_ID_CARD]", sent_user_msg.content)
        self.assertNotIn("110101199202023456", sent_user_msg.content)
        # 持久化历史保留原始输入
        self.assertIn("110101199202023456", loop.messages[0].content)


if __name__ == "__main__":
    unittest.main()
