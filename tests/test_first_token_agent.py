from Mojing.agent.first_token import _build_shared_context
from Mojing.api.routes.chat import _insert_opener_message
from simpleclaw.core.messages import AssistantMessage, ToolResultMessage, UserMessage


class _Loop:
    def __init__(self, messages):
        self.messages = messages


def test_shared_context_uses_latest_assistant_text_and_skips_tool_results():
    messages = [
        UserMessage("之前的问题"),
        AssistantMessage("短开场"),
        AssistantMessage("", []),
        ToolResultMessage(call_id="call_1", content="工具结果不应该进 opener 上下文"),
        AssistantMessage("主 agent 最终回复"),
    ]

    ctx = _build_shared_context(messages, consolidated_from=0)

    assert ctx.last_main_reply == "主 agent 最终回复"
    assert "工具结果不应该进 opener 上下文" not in ctx.active_window_text
    assert "短开场" in ctx.active_window_text
    assert ctx.context_version == 0


def test_insert_opener_message_after_current_user():
    loop = _Loop([
        UserMessage("旧问题"),
        AssistantMessage("旧回复"),
        UserMessage("新问题"),
        AssistantMessage("主回复"),
    ])

    _insert_opener_message(loop, messages_before=2, opener_text="我在听。")

    assert [type(m).__name__ for m in loop.messages] == [
        "UserMessage",
        "AssistantMessage",
        "UserMessage",
        "AssistantMessage",
        "AssistantMessage",
    ]
    assert loop.messages[3].content == "我在听。"
    assert loop.messages[4].content == "主回复"
