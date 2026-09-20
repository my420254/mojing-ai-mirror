"""Turn-interrupt policy for in-flight tool calls.

The product distinction is not whether background work ultimately continues.
It is whether the old turn stays blocked on tools, and whether unsubmitted
work is still allowed to go out.

  cancel  → ordinary read queries: cancel or abandon waiting
  detach  → durable/async tasks and issued writes: keep running, stop waiting
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Literal

from simpleclaw.tools.base import ToolResult

if TYPE_CHECKING:
    from simpleclaw.tools.base import Tool

InterruptPolicy = Literal["cancel", "detach"]

_DETACH_CATEGORIES = {"async_task", "sync_write"}


def is_interrupted(interrupt_event: asyncio.Event | None) -> bool:
    return interrupt_event is not None and interrupt_event.is_set()


def interrupt_policy_for(tool: "Tool | None") -> InterruptPolicy:
    """Classify how an in-flight tool should behave when the turn is interrupted."""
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
    """Model-visible skip result for a tool that did not finish because of interrupt."""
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
