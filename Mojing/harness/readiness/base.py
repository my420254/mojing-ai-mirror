"""Shared readiness contracts and helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


ACTIVE_STATUSES = {"queued", "running", "triggered"}


@dataclass(slots=True)
class CapabilityDecision:
    allowed: bool
    capability: str
    reason: str = ""
    phase: str = ""
    message_focus: str = ""
    facts: dict[str, Any] = field(default_factory=dict)


def status_of(task: dict[str, Any] | None) -> str:
    return str((task or {}).get("status") or "").strip().lower()


def stringify_time(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = str(value or "").strip()
    return text or None


def is_after(left: Any, right: Any) -> bool:
    left_dt = parse_time(left)
    right_dt = parse_time(right)
    if left_dt is None or right_dt is None:
        return False
    return left_dt > right_dt


def parse_time(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        dt = None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if dt is None:
            try:
                dt = datetime.fromisoformat(text)
            except ValueError:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt
