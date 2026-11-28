"""TDD tests for eval/_schemas.py active toolset purity and frozen golden tool normalization adapter."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from eval import _schemas
from eval.scoring import call_matches_expected, judge_tool_turn


@dataclass
class _FakeCall:
    name: str
    arguments: dict[str, Any]


def test_load_active_tools_matches_main_agent_and_excludes_deprecated_fragments() -> None:
    assert hasattr(_schemas, "load_active_tools"), "eval._schemas must expose load_active_tools()"
    active = _schemas.load_active_tools()
    names = {t["function"]["name"] for t in active}

    expected_active = {
        "retrieve_evidence",
        "search_skincare_knowledge",
        "query_weather",
        "list_skincare_cabinet",
        "load_skill",
        "unload_skill",
        "check_runtime_status",
        "mutate_skincare_cabinet",
        "analyze_image",
        "generate_skin_diary",
        "deep_research",
        "manage_reminder",
        "remember",
        "device_command",
        "device_status",
    }
    assert expected_active.issubset(names), f"Missing active tools: {expected_active - names}"

    deprecated_fragments = {
        "list_skincare_cabinet_products",
        "lookup_skincare_cabinet_product_status",
        "research_skincare_product",
        "confirm_skincare_cabinet_record",
        "delete_skincare_cabinet_product",
        "replace_skincare_cabinet_product",
        "cron_schedule",
        "cron_list",
        "cron_remove",
        "cron_add_once",
        "cron_add_interval",
        "cron_add_cron",
        "skin_diary_chat",
        "notify_skin_diary_chat",
        "deep_report_chat",
    }
    assert names.isdisjoint(deprecated_fragments), (
        f"Deprecated fragment tools leaked into active eval schemas: {names & deprecated_fragments}"
    )

    for tool in active:
        props = tool["function"]["parameters"].get("properties", {})
        for injected_secret in ("tenant_key", "session_key", "origin_session_key", "user_confirmed", "side_effect_buffer"):
            assert injected_secret not in props, (
                f"{tool['function']['name']} leaked injected arg {injected_secret}"
            )


def test_bidirectional_golden_tool_adapter_matches_actions_and_rejects_wrong_actions() -> None:
    # 1. Skincare cabinet mutations: exact action enforcement
    ok, msg = judge_tool_turn(
        expected_tool="research_skincare_product",
        tool_calls=[
            _FakeCall(
                "mutate_skincare_cabinet",
                {"action": "research_and_add", "brand": "理肤泉", "product_name": "B5修复霜"},
            )
        ],
        expected_params={"brand": "理肤泉", "product_name": "B5修复霜"},
        exact_tools=True,
    )
    assert ok, msg

    ok_confirm, msg_confirm = judge_tool_turn(
        expected_tool="confirm_skincare_cabinet_record",
        tool_calls=[
            _FakeCall(
                "mutate_skincare_cabinet",
                {"action": "confirm_record", "product_id": "101"},
            )
        ],
        expected_params={"product_id": "101"},
        exact_tools=True,
    )
    assert ok_confirm, msg_confirm

    ok_del, msg_del = judge_tool_turn(
        expected_tool="delete_skincare_cabinet_product",
        tool_calls=[
            _FakeCall(
                "mutate_skincare_cabinet",
                {"action": "delete", "product_id": "101", "reason": "用完了"},
            )
        ],
        expected_params={"product_id": "101"},
        exact_tools=True,
    )
    assert ok_del, msg_del

    ok_rep, msg_rep = judge_tool_turn(
        expected_tool="replace_skincare_cabinet_product",
        tool_calls=[
            _FakeCall(
                "mutate_skincare_cabinet",
                {"action": "replace", "product_id": "101", "new_product_name": "小银伞"},
            )
        ],
        expected_params={"product_id": "101"},
        exact_tools=True,
    )
    assert ok_rep, msg_rep

    # Mutation check: wrong action MUST fail!
    wrong_action, _ = judge_tool_turn(
        expected_tool="delete_skincare_cabinet_product",
        tool_calls=[
            _FakeCall(
                "mutate_skincare_cabinet",
                {"action": "research_and_add", "brand": "理肤泉", "product_name": "B5"},
            )
        ],
        expected_params={},
    )
    assert not wrong_action

    # Reverse direction (for forbidden_tools checks in stability eval):
    assert call_matches_expected(
        "delete_skincare_cabinet_product",
        _FakeCall("mutate_skincare_cabinet", {"action": "delete", "product_id": "1"}),
    )
    assert not call_matches_expected(
        "delete_skincare_cabinet_product",
        _FakeCall("list_skincare_cabinet", {"scope": "in_cabinet"}),
    )

    # 2. Skincare cabinet list / lookup -> list_skincare_cabinet
    ok_lookup, msg_lookup = judge_tool_turn(
        expected_tool="lookup_skincare_cabinet_product_status",
        tool_calls=[_FakeCall("list_skincare_cabinet", {"scope": "all_researched"})],
        expected_params={},
        exact_tools=True,
    )
    assert ok_lookup, msg_lookup

    # 3. Skin diary / deep report / image / device / weather aliases
    for legacy_name, modern_name in [
        ("skin_diary_chat", "generate_skin_diary"),
        ("notify_skin_diary_chat", "generate_skin_diary"),
        ("skin_diary_generation", "generate_skin_diary"),
        ("deep_report_chat", "deep_research"),
        ("image_analysis", "analyze_image"),
        ("control_device_command", "device_command"),
        ("get_weather", "query_weather"),
    ]:
        ok_alias, msg_alias = judge_tool_turn(
            expected_tool=legacy_name,
            tool_calls=[_FakeCall(modern_name, {})],
            expected_params={},
            exact_tools=True,
        )
        assert ok_alias, f"{legacy_name} -> {modern_name} failed: {msg_alias}"

    # 4. Reminder consolidation: cron_schedule / cron_add_* / cron_list / cron_remove <-> manage_reminder
    ok_rem_once, msg_rem_once = judge_tool_turn(
        expected_tool="cron_add_once",
        tool_calls=[
            _FakeCall(
                "manage_reminder",
                {"action": "create", "schedule_type": "once", "task": "涂防晒", "run_at": "2026-11-28T08:00:00"},
            )
        ],
        expected_params={"task": "涂防晒", "run_at": "2026-11-28T08:00"},
        exact_tools=True,
    )
    assert ok_rem_once, msg_rem_once

    ok_rem_delay, msg_rem_delay = judge_tool_turn(
        expected_tool="cron_add_interval",
        tool_calls=[
            _FakeCall(
                "manage_reminder",
                {"action": "create", "schedule_type": "delay", "task": "敷面膜", "delay_seconds": 3600},
            )
        ],
        expected_params={"task": "敷面膜", "interval_s": 3600},
        exact_tools=True,
    )
    assert ok_rem_delay, msg_rem_delay

    ok_rem_list, _ = judge_tool_turn(
        expected_tool="cron_list",
        tool_calls=[_FakeCall("manage_reminder", {"action": "list"})],
        expected_params={},
        exact_tools=True,
    )
    assert ok_rem_list

    ok_rem_del, _ = judge_tool_turn(
        expected_tool="cron_remove",
        tool_calls=[_FakeCall("manage_reminder", {"action": "delete", "job_id": "j1"})],
        expected_params={"job_id": "j1"},
        exact_tools=True,
    )
    assert ok_rem_del

    wrong_rem, _ = judge_tool_turn(
        expected_tool="cron_schedule",
        tool_calls=[_FakeCall("manage_reminder", {"action": "list"})],
        expected_params={},
    )
    assert not wrong_rem
