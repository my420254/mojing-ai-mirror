from Mojing.agent.cold_path import (
    _action_already_submitted,
    _fill_user_template,
    _normalize_cancel_items,
    _normalize_obligation_items,
)
from Mojing.runtime.obligations import (
    ACTION_GENERATE_DEEP_REPORT,
    ACTION_GENERATE_SKIN_DIARY,
    DEPENDENCY_IMAGE_ANALYSIS_SUCCEEDED,
)
from simpleclaw.harness.hooks import TurnContext


def test_fill_user_template_uses_turn_outputs_without_topic_state():
    text = _fill_user_template(
        template=(
            "media=<<<MEDIA_SIGNAL>>>\n"
            "user=<<<USER_MESSAGE>>>\n"
            "first=<<<FIRST_TOKEN_REPLY>>>\n"
            "main=<<<MAIN_ASSISTANT_REPLY>>>\n"
            "assistant=<<<ASSISTANT_REPLY>>>\n"
            "tools=<<<TOOL_FACTS>>>"
        ),
        user_message="图片分析好了也同步今天的护肤计划吧",
        first_token_reply="好呀",
        main_assistant_reply="等图片分析完成后，我会帮你同步今天的护肤计划。",
        assistant_reply="好呀\n等图片分析完成后，我会帮你同步今天的护肤计划。",
        media=[],
        current_topics={"legacy": "ignored"},
        current_mood={"label": "ignored"},
        tool_invocations=[{"tool_name": "generate_skin_diary", "status": "submitted"}],
    )

    assert "图片分析好了也同步今天的护肤计划吧" in text
    assert "等图片分析完成后" in text
    assert "无" in text
    assert "legacy" not in text
    assert "ignored" not in text
    assert "generate_skin_diary" in text


def test_normalize_obligation_items_keeps_only_supported_dependency():
    items = _normalize_obligation_items([
        {
            "action_type": ACTION_GENERATE_SKIN_DIARY,
            "dependency_type": DEPENDENCY_IMAGE_ANALYSIS_SUCCEEDED,
            "evidence": {"user_request": "分析完也同步护肤计划"},
        },
        {
            "action_type": ACTION_GENERATE_SKIN_DIARY,
            "dependency_type": "immediate",
        },
        {
            "action_type": ACTION_GENERATE_DEEP_REPORT,
            "dependency_type": DEPENDENCY_IMAGE_ANALYSIS_SUCCEEDED,
            "evidence": {"user_request": "分析完也帮我生成深度分析报告"},
        },
        {
            "action_type": "topic_reminder",
            "dependency_type": DEPENDENCY_IMAGE_ANALYSIS_SUCCEEDED,
        },
    ])

    assert len(items) == 2
    assert items[0]["action_type"] == ACTION_GENERATE_SKIN_DIARY
    assert items[0]["dependency_type"] == DEPENDENCY_IMAGE_ANALYSIS_SUCCEEDED
    assert items[1]["action_type"] == ACTION_GENERATE_DEEP_REPORT
    assert items[1]["dependency_type"] == DEPENDENCY_IMAGE_ANALYSIS_SUCCEEDED


def test_normalize_cancel_items_keeps_only_supported_action():
    assert _normalize_cancel_items([
        ACTION_GENERATE_SKIN_DIARY,
        ACTION_GENERATE_DEEP_REPORT,
        {"action_type": ACTION_GENERATE_SKIN_DIARY},
        {"action_type": ACTION_GENERATE_DEEP_REPORT},
        "topic_reminder",
    ]) == [
        ACTION_GENERATE_SKIN_DIARY,
        ACTION_GENERATE_DEEP_REPORT,
        ACTION_GENERATE_SKIN_DIARY,
        ACTION_GENERATE_DEEP_REPORT,
    ]


def test_action_already_submitted_from_tool_invocation():
    ctx = TurnContext(
        tenant_key="tenant-1",
        session_key="main:tenant-1",
        user_message="分析完给我生成今日肌肤日记",
        assistant_reply="我会帮你生成",
        tool_invocations=[
            {"tool_name": "generate_skin_diary", "status": "submitted"},
        ],
    )

    assert _action_already_submitted(ctx, ACTION_GENERATE_SKIN_DIARY)


def test_action_already_submitted_from_runtime_task():
    ctx = TurnContext(
        tenant_key="tenant-1",
        session_key="main:tenant-1",
        user_message="分析完给我生成今日肌肤日记",
        assistant_reply="我会帮你生成",
        runtime_tasks=[
            {"task_type": "skin_diary_generation", "status": "running"},
        ],
    )

    assert _action_already_submitted(ctx, ACTION_GENERATE_SKIN_DIARY)


def test_action_not_submitted_when_tool_was_blocked():
    ctx = TurnContext(
        tenant_key="tenant-1",
        session_key="main:tenant-1",
        user_message="分析完给我生成今日肌肤日记",
        assistant_reply="我会帮你生成",
        tool_invocations=[
            {"tool_name": "generate_skin_diary", "status": "blocked"},
        ],
    )

    assert not _action_already_submitted(ctx, ACTION_GENERATE_SKIN_DIARY)


def test_deep_report_action_already_submitted_from_tool_invocation():
    ctx = TurnContext(
        tenant_key="tenant-1",
        session_key="main:tenant-1",
        user_message="分析完给我生成深度分析报告",
        assistant_reply="等分析完成后我会帮你生成深度分析报告。",
        tool_invocations=[
            {"tool_name": "deep_report_chat", "status": "submitted"},
        ],
    )

    assert _action_already_submitted(ctx, ACTION_GENERATE_DEEP_REPORT)


def test_deep_report_action_already_submitted_from_runtime_task():
    ctx = TurnContext(
        tenant_key="tenant-1",
        session_key="main:tenant-1",
        user_message="分析完给我生成深度分析报告",
        assistant_reply="等分析完成后我会帮你生成深度分析报告。",
        runtime_tasks=[
            {"task_type": "deep_research", "status": "wait_external"},
        ],
    )

    assert _action_already_submitted(ctx, ACTION_GENERATE_DEEP_REPORT)


def test_deep_report_action_already_submitted_from_subagent_dispatch():
    ctx = TurnContext(
        tenant_key="tenant-1",
        session_key="main:tenant-1",
        user_message="分析完给我生成深度分析报告",
        assistant_reply="等分析完成后我会帮你生成深度分析报告。",
        runtime_tasks=[
            {
                "task_type": "subagent_dispatch",
                "status": "running",
                "input_json": {"session_key": "deep_report:tenant-1"},
            },
        ],
    )

    assert _action_already_submitted(ctx, ACTION_GENERATE_DEEP_REPORT)


def test_deep_report_action_not_submitted_when_tool_was_blocked():
    ctx = TurnContext(
        tenant_key="tenant-1",
        session_key="main:tenant-1",
        user_message="分析完给我生成深度分析报告",
        assistant_reply="等分析完成后我会帮你生成深度分析报告。",
        tool_invocations=[
            {"tool_name": "deep_report_chat", "status": "blocked"},
        ],
    )

    assert not _action_already_submitted(ctx, ACTION_GENERATE_DEEP_REPORT)
