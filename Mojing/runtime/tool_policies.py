"""Reusable policies for tool-triggered runtime tasks."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime

from simpleclaw.tools.base import ToolResult
from Mojing.storage.runtime_task_repo import RuntimeTaskRepository


async def time_window_dedupe(
    *,
    runtime_task_repo: RuntimeTaskRepository,
    tenant_key: str,
    task_type: str,
    dedupe_window_s: int,
    estimated_total_min: int,
    in_progress_focus: Callable[[int, int], str],
    likely_done_focus: Callable[[int], str],
) -> ToolResult | None:
    """触发型工具的时间窗 dedupe 策略。

    返回 None 表示调用方继续正常派发；返回 ToolResult 表示命中 dedupe 并短路。
    当前 source=time_estimate，未来接入真实业务状态后可优先返回 source=report_status。
    """
    latest = await runtime_task_repo.find_latest_task_for(
        tenant_key=tenant_key,
        task_type=task_type,
    )
    if not latest:
        return None
    if str(latest.get("status") or "") == "failed":
        return None

    created_at = latest.get("created_at")
    if isinstance(created_at, str):
        created_at = datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S")
    if not isinstance(created_at, datetime):
        return None

    elapsed_s = (datetime.utcnow() - created_at).total_seconds()
    if not (0 <= elapsed_s < dedupe_window_s):
        return None

    elapsed_min = max(1, int(elapsed_s // 60))
    if elapsed_min < estimated_total_min:
        remaining_min = estimated_total_min - elapsed_min
        return ToolResult(
            content=json.dumps(
                {
                    "ok": True,
                    "action": "deduped",
                    "phase": "in_progress",
                    "source": "time_estimate",
                    "elapsed_minutes": elapsed_min,
                    "estimated_remaining_minutes": remaining_min,
                    "message_focus": in_progress_focus(elapsed_min, remaining_min),
                },
                ensure_ascii=False,
            )
        )

    return ToolResult(
        content=json.dumps(
            {
                "ok": True,
                "action": "deduped",
                "phase": "likely_done",
                "source": "time_estimate",
                "elapsed_minutes": elapsed_min,
                "message_focus": likely_done_focus(elapsed_min),
            },
            ensure_ascii=False,
        )
    )
