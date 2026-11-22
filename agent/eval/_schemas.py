"""Extract real model-visible tool schemas from Mojing Tool classes (class attrs only, no instantiation)."""

from __future__ import annotations

import importlib
import inspect

MODULES = [
    "Mojing.tools.skincare_cabinet",
    "Mojing.tools.retrieve_evidence",
    "Mojing.tools.weather",
    "Mojing.tools.image_tools",
    "Mojing.tools.deep_research",
    "Mojing.tools.device_command",
    "Mojing.tools.device_status",
    "Mojing.tools.skin_diary_generation",
    "Mojing.tools.cron_tools",
    "Mojing.tools.runtime_status",
    "Mojing.tools.deep_report_chat",
    "Mojing.tools.notify_skin_diary",
]


def load_tools() -> list[dict]:
    from Mojing.tools.base import Tool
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
                    from Mojing.tools.base import injected_arg_names_for_schema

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


if __name__ == "__main__":
    for t in load_tools():
        print(t["function"]["name"], len(t["function"]["description"]))
