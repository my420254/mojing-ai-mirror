"""Deterministic checks for golden tool turns.

Tuples of tool names mean any one of them is acceptable, unless
require_all_tools is set. Numbers are compared by value. Nested objects
such as device_command.params are compared key by key.
"""

from __future__ import annotations

from typing import Any


def param_mismatches(
    expected: dict[str, Any], actual: Any, prefix: str = ""
) -> list[str]:
    if not isinstance(actual, dict):
        where = prefix or "参数"
        return [f"{where}: 期望对象, 实际为 {actual!r}"]
    mismatches: list[str] = []
    for key, exp in expected.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if key not in actual:
            mismatches.append(f"{path}: 缺少, 期望 {exp!r}")
            continue
        got = actual[key]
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


_LEGACY_CRON_MODE: dict[str, str] = {
    "cron_add_once": "once",
    "cron_add_interval": "interval",
    "cron_add_cron": "cron",
}


def _call_matches_expected(expected_name: str, call: Any) -> bool:
    if call.name == expected_name:
        return True
    expected_mode = _LEGACY_CRON_MODE.get(expected_name)
    if expected_mode and call.name == "cron_schedule":
        args = call.arguments or {}
        return isinstance(args, dict) and args.get("mode") == expected_mode
    return False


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
            return False, f"意外调用工具: {[c.name for c in calls]}"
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
            any(_call_matches_expected(exp_name, c) for c in calls)
            for exp_name in required
        ):
            return (
                False,
                f"工具应恰好是 {required}，实际调用: {[c.name for c in calls]}",
            )
    if require_all_tools:
        missing = [
            name
            for name in required
            if not any(_call_matches_expected(name, c) for c in calls)
        ]
        if missing:
            return False, f"缺少工具 {missing}，实际调用: {[c.name for c in calls]}"
        mismatches: list[str] = []
        for exp_name in required:
            matched_call = next(
                (c for c in calls if _call_matches_expected(exp_name, c)), None
            )
            if matched_call is None:
                continue
            spec = by_tool.get(exp_name, params if not by_tool else {})
            mismatches.extend(param_mismatches(spec, matched_call.arguments or {}))
        if mismatches:
            return False, "工具参数不符合预期: " + ", ".join(mismatches)
        return True, ""

    matched = next(
        (
            call
            for call in calls
            if any(_call_matches_expected(exp_name, call) for exp_name in required)
        ),
        None,
    )
    if matched is None:
        return (
            False,
            f"未匹配到预期工具 {required}，实际调用: {[c.name for c in calls]}",
        )
    mismatches = param_mismatches(params, matched.arguments or {})
    if mismatches:
        return False, "工具参数不符合预期: " + ", ".join(mismatches)
    return True, ""
