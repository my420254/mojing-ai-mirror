"""Extract real model-visible tool schemas from Mojing Tool classes (class attrs only, no instantiation)."""

from __future__ import annotations

import importlib
import inspect

MODULES = [
    "Mojing.tools.retrieve_evidence",
    "Mojing.tools.search_skincare_knowledge",
    "Mojing.tools.weather",
    "Mojing.tools.skincare_cabinet",
    "Mojing.tools.builtin.skill",
    "Mojing.tools.runtime_status",
    "Mojing.tools.image_tools",
    "Mojing.tools.skin_diary_generation",
    "Mojing.tools.deep_research",
    "Mojing.tools.cron_tools",
    "Mojing.tools.remember",
    "Mojing.tools.device_command",
    "Mojing.tools.device_status",
]

# 现行 MainAgent 真实注册并可向模型暴露的工具全集（6 常驻 + 7 按需解锁 + 2 硬件端工具）
ACTIVE_MAIN_AGENT_TOOL_NAMES: frozenset[str] = frozenset(
    {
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
)


def load_tools(*, include_legacy: bool = True) -> list[dict]:
    """提取工具 OpenAI Function Schema。

    入参说明:
        include_legacy: 为 True 时包含兼容层旧工具类以供静态注入参数审计单测校验；
                        为 False 时严格过滤为现行 MainAgent 活跃工具集（供评测 Runner 使用）。
    """
    from Mojing.tools.base import Tool, injected_arg_names_for_schema
    from Mojing.tools.runtime_status import (
        _runtime_status_description,
        _runtime_status_parameters,
        _runtime_status_targets,
    )

    out, seen = [], set()
    for m in MODULES:
        mod = importlib.import_module(m)
        for _, cls in inspect.getmembers(mod, inspect.isclass):
            if issubclass(cls, Tool) and cls is not Tool and cls.__module__ == m:
                fields = getattr(cls, "model_fields", {})
                name = getattr(cls, "name", None) or (
                    fields["name"].default if "name" in fields else None
                )
                if not name or name in seen:
                    continue
                if not include_legacy and name not in ACTIVE_MAIN_AGENT_TOOL_NAMES:
                    continue
                seen.add(name)
                desc = getattr(cls, "description", None) or (
                    fields["description"].default if "description" in fields else ""
                )
                args_schema = getattr(cls, "args_schema", None) or (
                    fields["args_schema"].default if "args_schema" in fields else None
                )
                if args_schema is not None and hasattr(
                    args_schema, "model_json_schema"
                ):
                    params = args_schema.model_json_schema()
                    injected = injected_arg_names_for_schema(args_schema)
                    if injected:
                        props = params.get("properties")
                        if isinstance(props, dict):
                            for fname in injected:
                                props.pop(fname, None)
                        req = params.get("required")
                        if isinstance(req, list):
                            params["required"] = [r for r in req if r not in injected]
                else:
                    params = getattr(cls, "parameters", None) or (
                        fields["parameters"].default
                        if "parameters" in fields
                        else {"type": "object", "properties": {}}
                    )
                if name == "check_runtime_status":
                    targets = _runtime_status_targets(
                        include_deep_report=True, include_skin_diary=True
                    )
                    desc = _runtime_status_description(
                        include_deep_report=True, include_skin_diary=True
                    )
                    params = _runtime_status_parameters(targets)
                out.append(
                    {
                        "type": "function",
                        "function": {
                            "name": name,
                            "description": desc,
                            "parameters": params,
                        },
                    }
                )
    return out


def load_active_tools() -> list[dict]:
    """返回精确对齐现行 MainAgent 的纯净活跃工具 Schema 列表（零废弃碎片工具）。"""
    return load_tools(include_legacy=False)


if __name__ == "__main__":
    for t in load_active_tools():
        print(t["function"]["name"], len(t["function"]["description"]))
