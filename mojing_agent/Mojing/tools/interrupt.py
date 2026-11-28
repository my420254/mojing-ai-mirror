from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Literal

from Mojing.tools.base import ToolResult

if TYPE_CHECKING:
    from Mojing.tools.base import Tool

InterruptPolicy = Literal["cancel", "detach"]

_DETACH_CATEGORIES = {"async_task", "sync_write"}


def is_interrupted(interrupt_event: asyncio.Event | None) -> bool:
    return interrupt_event is not None and interrupt_event.is_set()


def interrupt_policy_for(tool: Tool | None) -> InterruptPolicy:
    if tool is None:
        return "cancel"
    if str(getattr(tool, "execution_mode", "inline") or "inline") == "durable":
        return "detach"
    category = str(getattr(tool, "tool_category", "") or "sync_read").strip()
    if category in _DETACH_CATEGORIES:
        return "detach"
    if bool(getattr(tool, "destructive", False)):
        return "detach"
    return "cancel"


def interrupted_result(tool_name: str, stage: str) -> ToolResult:
    return ToolResult(
        content=json.dumps(
            {
                "ok": False,
                "action": "interrupted",
                "status": stage,
                "tool": tool_name,
                "error": f"Tool '{tool_name}' skipped after turn interrupt ({stage})",
            },
            ensure_ascii=False,
        ),
        ok=False,
        persist_to_history=False,
    )
