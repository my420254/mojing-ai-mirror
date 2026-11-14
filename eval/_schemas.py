"""Extract real model-visible tool schemas from Mojing Tool classes (class attrs only, no instantiation)."""
from __future__ import annotations
import importlib, inspect

MODULES = [
    "Mojing.tools.skincare_cabinet", "Mojing.tools.retrieve_evidence", "Mojing.tools.weather",
    "Mojing.tools.image_tools", "Mojing.tools.deep_research", "Mojing.tools.device_command",
    "Mojing.tools.device_status", "Mojing.tools.skin_diary_generation", "Mojing.tools.cron_tools",
    "Mojing.tools.runtime_status", "Mojing.tools.deep_report_chat", "Mojing.tools.notify_skin_diary",
]

def load_tools() -> list[dict]:
    from simpleclaw.tools.base import Tool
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
                name = getattr(cls, "name", None)
                if not name or name in seen:
                    continue
                seen.add(name)
                desc = cls.description
                params = getattr(cls, "parameters", {"type": "object", "properties": {}})
                if name == "check_runtime_status":
                    targets = _runtime_status_targets(include_deep_report=True, include_skin_diary=True)
                    desc = _runtime_status_description(include_deep_report=True, include_skin_diary=True)
                    params = _runtime_status_parameters(targets)
                out.append({"type": "function", "function": {
                    "name": name, "description": desc, "parameters": params}})
    return out

if __name__ == "__main__":
    for t in load_tools():
        print(t["function"]["name"], len(t["function"]["description"]))
