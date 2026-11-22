"""时间、UTC ISO 格式化与首字延迟（TTFT）高精度计时通用辅助工具。"""

from __future__ import annotations

import time
from contextvars import ContextVar, Token
from datetime import UTC, datetime

_turn_start: ContextVar[float | None] = ContextVar("turn_start", default=None)


def now_ms() -> int:
    """获取当前 UNIX 毫秒时间戳。"""
    return int(time.time() * 1000)


def utc_now() -> str:
    """返回标准 UTC ISO-8601 字符串（以 ``Z`` 结尾）。"""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def mark_turn_start() -> Token[float | None]:
    return _turn_start.set(time.perf_counter())


def reset_turn_start(token: Token[float | None] | None) -> None:
    if token is not None:
        _turn_start.reset(token)


def elapsed_ms() -> int:
    start = _turn_start.get()
    if start is None:
        return -1
    return int((time.perf_counter() - start) * 1000)
