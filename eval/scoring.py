"""Deterministic checks and bidirectional tool normalization adapter for frozen golden turns.

Tuples of tool names mean any one of them is acceptable, unless
require_all_tools is set. Numbers are compared by value. Nested objects
such as device_command.params are compared key by key.
"""

from __future__ import annotations

from typing import Any

# 等价重命名工具组（无子动作拆分）
_EQUIVALENT_TOOL_GROUPS: tuple[frozenset[str], ...] = (
    frozenset(
        {
            "list_skincare_cabinet",
            "list_skincare_cabinet_products",
            "lookup_skincare_cabinet_product_status",
        }
    ),
    frozenset(
        {
            "generate_skin_diary",
            "skin_diary_chat",
            "notify_skin_diary_chat",
            "skin_diary_generation",
        }
    ),
    frozenset({"deep_research", "deep_report_chat"}),
    frozenset({"analyze_image", "image_analysis"}),
    frozenset({"device_command", "control_device_command"}),
    frozenset({"device_status", "query_device_status", "get_device_status"}),
    frozenset({"query_weather", "get_weather"}),
)

# 护肤柜历史单工具名 -> mutate_skincare_cabinet 允许的 action 集合
_CABINET_LEGACY_TO_ACTIONS: dict[str, frozenset[str]] = {
    "research_skincare_product": frozenset({"research_and_add", "research"}),
    "confirm_skincare_cabinet_record": frozenset({"confirm_record"}),
    "delete_skincare_cabinet_product": frozenset({"delete"}),
    "replace_skincare_cabinet_product": frozenset({"replace"}),
}

# 定时提醒历史单工具名 -> (cron_schedule.mode, manage_reminder.action, manage_reminder.schedule_type)
_LEGACY_CRON_MODE: dict[str, str] = {
    "cron_add_once": "once",
    "cron_add_interval": "interval",
    "cron_add_cron": "cron",
}

# 参数键名无损兼容别名（历史冻结题库键名 -> 现行合并工具键名元组）
_PARAM_KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "interval_s": ("delay_seconds",),
    "delay_seconds": ("interval_s",),
    "old_product_id": ("product_id",),
    "product_id": ("old_product_id",),
    "mode": ("schedule_type",),
    "schedule_type": ("mode",),
}


def _call_name_and_args(call: Any) -> tuple[str, dict[str, Any]]:
    if isinstance(call, dict):
        name = str(call.get("name") or "").strip()
        raw_args = call.get("arguments")
        if raw_args is None:
            raw_args = call.get("args")
    else:
        name = str(getattr(call, "name", "") or "").strip()
        raw_args = getattr(call, "arguments", None)
        if raw_args is None:
            raw_args = getattr(call, "args", None)
    return name, (dict(raw_args) if isinstance(raw_args, dict) else {})


def _resolve_actual_param(key: str, actual: dict[str, Any]) -> tuple[bool, Any]:
    if key in actual:
        return True, actual[key]
    for alias in _PARAM_KEY_ALIASES.get(key, ()):
        if alias in actual:
            return True, actual[alias]
    return False, None


def param_mismatches(
    expected: dict[str, Any], actual: Any, prefix: str = ""
) -> list[str]:
    if not isinstance(actual, dict):
        where = prefix or "参数"
        return [f"{where}: 期望对象, 实际为 {actual!r}"]
    mismatches: list[str] = []
    for key, exp in expected.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        found, got = _resolve_actual_param(key, actual)
        if not found:
            mismatches.append(f"{path}: 缺少, 期望 {exp!r}")
            continue
        if isinstance(exp, dict):
            mismatches.extend(param_mismatches(exp, got, path))
        elif isinstance(exp, bool):
            if got is not exp:
                mismatches.append(f"{path}: 期望 {exp!r}, 实际为 {got!r}")
        elif isinstance(exp, (int, float)):
            try:
                same = float(got) == float(exp)
            except (TypeError, ValueError):
                same = False
            if not same:
                mismatches.append(f"{path}: 期望 {exp!r}, 实际为 {got!r}")
        elif isinstance(exp, str):
            # mode="interval" 与 schedule_type="delay" 等价
            if key in {"mode", "schedule_type"} and {exp, str(got)} == {"interval", "delay"}:
                continue
            if exp not in str(got):
                mismatches.append(f"{path}: 期望包含 {exp!r}, 实际为 {got!r}")
        elif got != exp:
            mismatches.append(f"{path}: 期望 {exp!r}, 实际为 {got!r}")
    return mismatches


def judge_reply(
    text: str,
    *,
    required: tuple[str, ...] = (),
    forbidden: tuple[str, ...] = (),
) -> tuple[bool, str]:
    body = text or ""
    missing = [item for item in required if item not in body]
    if missing:
        return False, f"回答缺少 {missing}"
    hit = [item for item in forbidden if item in body]
    if hit:
        return False, f"回答含有不该出现的内容 {hit}"
    return True, ""


def call_matches_expected(expected_name: str, call: Any) -> bool:
    """双向无损判定工具调用是否匹配历史冻结黄金集或现行合并工具规格（含 action / schedule_type 槽位核验）。"""
    exp = str(expected_name or "").strip()
    actual_name, args = _call_name_and_args(call)
    if not exp or not actual_name:
        return False
    if actual_name == exp:
        return True

    # 1. 同义重命名工具组双向匹配
    for group in _EQUIVALENT_TOOL_GROUPS:
        if exp in group and actual_name in group:
            return True

    # 2. 护肤柜变更工具合并适配：legacy <-> mutate_skincare_cabinet(action=...)
    allowed_actions = _CABINET_LEGACY_TO_ACTIONS.get(exp)
    if allowed_actions is not None and actual_name == "mutate_skincare_cabinet":
        return str(args.get("action") or "").strip() in allowed_actions
    if exp == "mutate_skincare_cabinet" and actual_name in _CABINET_LEGACY_TO_ACTIONS:
        return True

    # 3. 定时提醒工具合并适配：cron_add_* / cron_schedule / cron_list / cron_remove <-> manage_reminder
    expected_mode = _LEGACY_CRON_MODE.get(exp)
    if expected_mode is not None:
        if actual_name == "cron_schedule":
            return str(args.get("mode") or "").strip() == expected_mode
        if actual_name == "manage_reminder":
            if str(args.get("action") or "").strip() != "create":
                return False
            sched = str(args.get("schedule_type") or args.get("mode") or "").strip()
            if expected_mode == "interval":
                return sched in {"delay", "interval"}
            return sched == expected_mode

    if exp == "cron_schedule" and actual_name == "manage_reminder":
        return str(args.get("action") or "").strip() == "create"
    if exp == "cron_list" and actual_name == "manage_reminder":
        return str(args.get("action") or "").strip() == "list"
    if exp == "cron_remove" and actual_name == "manage_reminder":
        return str(args.get("action") or "").strip() in {"delete", "remove"}

    if exp == "manage_reminder" and actual_name in {
        "cron_schedule",
        "cron_list",
        "cron_remove",
        "cron_add_once",
        "cron_add_interval",
        "cron_add_cron",
    }:
        return True

    return False


# 保留模块内旧私有函数名以防外部脚本引用
_call_matches_expected = call_matches_expected


def judge_tool_turn(
    *,
    expected_tool: str | tuple[Any, ...] | None,
    tool_calls: list[Any],
    expected_params: dict[str, Any] | None,
    require_all_tools: bool = False,
    expected_params_by_tool: dict[str, dict[str, Any]] | None = None,
    exact_tools: bool = False,
) -> tuple[bool, str]:
    calls = list(tool_calls)
    if expected_tool is None:
        if calls:
            return False, f"意外调用工具: {[_call_name_and_args(c)[0] for c in calls]}"
        return True, ""

    expected = (
        (expected_tool,) if isinstance(expected_tool, str) else tuple(expected_tool)
    )
    if None in expected and not calls:
        return True, ""

    required = [name for name in expected if name is not None]
    params = expected_params or {}
    by_tool = expected_params_by_tool or {}
    if exact_tools:
        if len(calls) != len(required) or not all(
            any(call_matches_expected(exp_name, c) for c in calls)
            for exp_name in required
        ):
            return (
                False,
                f"工具应恰好是 {required}，实际调用: {[_call_name_and_args(c)[0] for c in calls]}",
            )
    if require_all_tools:
        missing = [
            name
            for name in required
            if not any(call_matches_expected(name, c) for c in calls)
        ]
        if missing:
            return (
                False,
                f"缺少工具 {missing}，实际调用: {[_call_name_and_args(c)[0] for c in calls]}",
            )
        mismatches: list[str] = []
        for exp_name in required:
            matched_call = next(
                (c for c in calls if call_matches_expected(exp_name, c)), None
            )
            if matched_call is None:
                continue
            spec = by_tool.get(exp_name, params if not by_tool else {})
            mismatches.extend(param_mismatches(spec, _call_name_and_args(matched_call)[1]))
        if mismatches:
            return False, "工具参数不符合预期: " + ", ".join(mismatches)
        return True, ""

    matched = next(
        (
            call
            for call in calls
            if any(call_matches_expected(exp_name, call) for exp_name in required)
        ),
        None,
    )
    if matched is None:
        return (
            False,
            f"未匹配到预期工具 {required}，实际调用: {[_call_name_and_args(c)[0] for c in calls]}",
        )
    mismatches = param_mismatches(params, _call_name_and_args(matched)[1])
    if mismatches:
        return False, "工具参数不符合预期: " + ", ".join(mismatches)
    return True, ""
