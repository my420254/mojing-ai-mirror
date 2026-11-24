"""工具触发型运行时异步任务的可复用准入与去重策略定义。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from loguru import logger

from Mojing.harness.readiness.base import ACTIVE_STATUSES, normalize_status
from Mojing.runtime.tool_runtime.results import tool_deduped
from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
from Mojing.tools.base import ToolResult


async def time_window_dedupe(
    *,
    runtime_task_repo: RuntimeTaskRepository,
    tenant_key: str,
    task_type: str,
    dedupe_window_s: int,
    estimated_total_min: int,
    in_progress_focus: Callable[[int, int], str],
    card_for_latest: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    same_request: Callable[[dict[str, Any]], bool] | None = None,
) -> ToolResult | None:
    """触发型工具的 active-task dedupe 策略。

    返回 None 表示调用方继续正常派发；返回 ToolResult 表示命中 dedupe 并短路。

    这里只基于 RuntimeTask 的事实状态做去重：queued / running / wait_external
    说明同类任务已经在处理。窗口过期后不再短路，让调用方可以重新派发，避免
    monitor 异常时 active 任务永久挡住新请求。
    """
    if int(dedupe_window_s) <= 0:
        return None

    latest = await runtime_task_repo.find_latest_task_for(
        tenant_key=tenant_key,
        task_type=task_type,
    )
    if not latest:
        return None
    task_status = normalize_status(latest.get("status"))
    if task_status not in ACTIVE_STATUSES:
        return None
    if same_request is not None and not same_request(latest):
        return None

    created_at = latest.get("created_at")
    if isinstance(created_at, str):
        try:
            created_at = datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            created_at = None
    elapsed_min = 0
    if isinstance(created_at, datetime):
        now = (
            datetime.now(UTC)
            if created_at.tzinfo is not None
            else datetime.now(UTC).replace(tzinfo=None)
        )
        elapsed_s = max(0.0, (now - created_at).total_seconds())
        if elapsed_s >= int(dedupe_window_s):
            task_id = str(latest.get("task_id") or "").strip()
            if task_id and hasattr(runtime_task_repo, "mark_failed"):
                try:
                    await runtime_task_repo.mark_failed(
                        task_id,
                        error=f"TIMEOUT: 任务超时（已等待 {int(elapsed_s)} 秒，超过阈值 {int(dedupe_window_s)} 秒）",
                        summary="任务已超时",
                    )
                except Exception as exc:
                    logger.warning(
                        "time_window_dedupe auto-fail stale task failed: {}", exc
                    )
            return None
        elapsed_min = max(1, int(elapsed_s // 60))
    remaining_min = max(0, int(estimated_total_min) - elapsed_min) if elapsed_min else 0
    extra: dict[str, Any] = {}
    if card_for_latest is not None:
        card = card_for_latest(latest)
        if card:
            extra["card"] = card
    task_id = str(latest.get("task_id") or "").strip()
    if task_id:
        extra.setdefault("task_id", task_id)

    return tool_deduped(
        reason="active_runtime_task",
        phase="in_progress",
        source="runtime_task_status",
        runtime_task_status=task_status,
        elapsed_minutes=elapsed_min,
        estimated_remaining_minutes=remaining_min,
        dedupe_window_seconds=int(dedupe_window_s),
        message_focus=in_progress_focus(elapsed_min, remaining_min),
        **extra,
    )
