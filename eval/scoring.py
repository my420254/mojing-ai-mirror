"""Deterministic checks for golden tool turns.

Tuples of tool names mean any one of them is acceptable, unless
require_all_tools is set. Numbers are compared by value. Nested objects
such as device_command.params are compared key by key.
"""

from __future__ import annotations

from typing import Any


def param_mismatches(expected: dict[str, Any], actual: Any, prefix: str = "") -> list[str]:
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

    expected = (expected_tool,) if isinstance(expected_tool, str) else tuple(expected_tool)
    if None in expected and not calls:
        return True, ""

    required = [name for name in expected if name is not None]
    params = expected_params or {}
    by_tool = expected_params_by_tool or {}
    if exact_tools:
        actual = [call.name for call in calls]
        if sorted(actual) != sorted(required) or len(actual) != len(set(actual)):
            return False, f"工具应恰好是 {required}，实际调用: {actual}"
    if require_all_tools:
        names = {c.name for c in calls}
        missing = [name for name in required if name not in names]
        if missing:
            return False, f"缺少工具 {missing}，实际调用: {[c.name for c in calls]}"
        mismatches: list[str] = []
        for call in calls:
            if call.name not in required:
                continue
            spec = by_tool.get(call.name, params if not by_tool else {})
            mismatches.extend(param_mismatches(spec, call.arguments or {}))
        if mismatches:
            return False, "工具参数不符合预期: " + ", ".join(mismatches)
        return True, ""

    matched = next((call for call in calls if call.name in required), None)
    if matched is None:
        return False, f"未匹配到预期工具 {required}，实际调用: {[c.name for c in calls]}"
    mismatches = param_mismatches(params, matched.arguments or {})
    if mismatches:
        return False, "工具参数不符合预期: " + ", ".join(mismatches)
    return True, ""
