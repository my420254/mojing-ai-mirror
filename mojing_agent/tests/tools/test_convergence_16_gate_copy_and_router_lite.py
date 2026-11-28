"""工单 16 TDD：DeepReportGate 防内部指令泄露 & 四大外部服务全量默认走 STANDARD (lite)。"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from Mojing.agent.router import RouteLane, classify_turn_intent
from Mojing.harness.tool_gates import DeepReportGate, ToolInvocationContext


@pytest.mark.asyncio
async def test_deep_report_gate_already_today_uses_user_facing_copy_only() -> None:
    readiness = MagicMock()
    readiness.check_deep_research_generation = AsyncMock(
        return_value=SimpleNamespace(
            allowed=True,
            facts={"latest_deep_report_at": datetime.now(UTC).isoformat()},
        )
    )
    gate = DeepReportGate(readiness)
    ctx = ToolInvocationContext(
        tool_name="deep_research",
        tenant_key="u-16",
        session_key="main:s-16",
        params={"query": "我想做深度报告"},
        metadata={"tenant_key": "u-16", "query": "我想做深度报告"},
    )
    decision = await gate.before_tool(ctx)
    assert decision is not None
    assert decision.allowed is False
    assert decision.reason == "deep_report_already_today"
    # 严禁向用户透传第三人称内部指令词
    for forbidden in ("只有用户", "不要说", "请打开已有报告继续解释", "才可以再生成一次"):
        assert forbidden not in decision.message_focus


def test_external_service_triggers_route_to_standard_while_complex_analysis_keeps_hard() -> None:
    # 深度报告 / 肌肤日记 / 测肤图片 / 护肤品录入 / 卡片点击 / 系统事件全部走 STANDARD (lite)
    assert classify_turn_intent("我想做深度报告") == RouteLane.STANDARD
    assert classify_turn_intent("生成深度报告") == RouteLane.STANDARD
    assert classify_turn_intent("请立刻为我生成今天的个人肌肤日记并同步档案") == RouteLane.STANDARD
    assert classify_turn_intent("把这瓶保湿霜帮我记进护肤柜") == RouteLane.STANDARD
    assert classify_turn_intent("帮我看看", media=["https://cdn.example.com/face.jpg"]) == RouteLane.STANDARD
    assert classify_turn_intent("确认入柜", card_id="card_123") == RouteLane.STANDARD
    assert classify_turn_intent("[设备/系统事件] 深度报告已完成") == RouteLane.STANDARD

    # 纯复杂多源跨周期对比仍保留 HARD (pro) 保底
    assert (
        classify_turn_intent("对比我近两个月拍的所有皮肤照片评估水油和痘印变化曲线")
        == RouteLane.HARD
    )


@pytest.mark.asyncio
async def test_live_route_main_turn_and_aroute_timeout_fail_open_to_standard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import patch

    from Mojing.agent.semantic_router import (
        LANE_STANDARD,
        aroute_semantic,
        get_semantic_router,
    )
    from Mojing.agent.turn_orchestrator import route_main_turn

    container = SimpleNamespace(lite_llm=object(), llm=object())
    loop = SimpleNamespace(messages=[])
    card_decision = await route_main_turn(
        message="确认入柜",
        container=container,
        loop=loop,
        tenant_key="u-16",
        session_key="main:s-16",
        card_id="card-1",
    )
    assert card_decision.lane == RouteLane.STANDARD.value
    assert card_decision.source == "l0_card_action"

    class _TimeoutSem:
        async def acquire(self) -> None:
            raise TimeoutError

    with patch("Mojing.agent.semantic_router._get_embed_semaphore", return_value=_TimeoutSem()):
        res = await aroute_semantic("今天紫外线强吗", timeout_s=0.01)
    assert res.lane == LANE_STANDARD
    assert res.source == "l1_error_fail_open"

    # 灰区（高阈值导致无法高置信直出）必须落入 l1_gray_standard
    router = get_semantic_router()
    router.ensure_initialized()
    gray_res = router.predict("今天有点说不上来哪里怪怪的", prob_threshold=0.99, margin_threshold=0.99)
    assert gray_res.lane == LANE_STANDARD
    assert gray_res.source == "l1_gray_standard"

    # Mutation check: 提高 _same_day_report_blocks_generation 阈值逻辑破坏时门禁行为必变
    monkeypatch.setattr(
        "Mojing.harness.tool_gates._same_day_report_blocks_generation",
        lambda _ctx, _facts: False,
    )
    readiness = MagicMock()
    readiness.check_deep_research_generation = AsyncMock(
        return_value=SimpleNamespace(
            allowed=True,
            facts={"latest_deep_report_at": datetime.now(UTC).isoformat()},
        )
    )
    gate = DeepReportGate(readiness)
    mutated = await gate.before_tool(
        ToolInvocationContext(
            tool_name="deep_research",
            tenant_key="u-16",
            session_key="main:s-16",
            params={"query": "我想做深度报告"},
        )
    )
    assert mutated is None
