"""Whether a failed external task should make the agent speak.

HotGo owns retry and the user-visible card. Agent only reads the number
already stored on this task, so the first two failures stay out of chat.
"""

from __future__ import annotations

from typing import Any

AUTO_RETRY_LIMIT = 3


def auto_retry_attempt(task: Any, payload: dict[str, Any] | None = None) -> int:
    sources: list[Any] = []
    if isinstance(task, dict):
        sources.extend([task.get("input_json"), task.get("payload")])
    else:
        sources.append(getattr(task, "input_json", None))
    sources.append(payload)
    for source in sources:
        if not isinstance(source, dict):
            continue
        raw = source.get("auto_retry_attempt")
        if raw in (None, ""):
            continue
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            return 1
    return 1


def should_notify_auto_retry_failure(attempt: int) -> bool:
    return attempt >= AUTO_RETRY_LIMIT
