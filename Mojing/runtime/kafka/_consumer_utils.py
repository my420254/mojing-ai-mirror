"""Kafka 状态消费者共用的有界幂等去重缓存与数据库终态判重辅助函数。"""

from __future__ import annotations

import inspect
from collections import OrderedDict
from collections.abc import Iterator
from typing import Any

TERMINAL_TASK_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "failed", "cancelled", "completed"}
)


class BoundedDedupeCache:
    """兼顾 ''set'' 式 ''add''/''in'' 语义的有界 FIFO/LRU 消费幂等去重缓存，防止无限内存增长。"""

    def __init__(self, max_size: int = 4096) -> None:
        self._max_size = max(1, int(max_size))
        self._entries: OrderedDict[str, None] = OrderedDict()

    def add(self, key: str) -> None:
        clean = str(key or "").strip()
        if not clean:
            return
        if clean in self._entries:
            self._entries.move_to_end(clean)
            return
        self._entries[clean] = None
        while len(self._entries) > self._max_size:
            self._entries.popitem(last=False)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and key in self._entries

    def __len__(self) -> int:
        return len(self._entries)

    def __iter__(self) -> Iterator[str]:
        return iter(self._entries.keys())


def extract_task_status(row: Any) -> str:
    if row is None:
        return ""
    if isinstance(row, dict):
        raw = row.get("status")
    else:
        raw = getattr(row, "status", None)
    return str(raw or "").strip().lower()


async def is_terminal_runtime_task(runtime_task_repo: Any, task_id: str) -> bool:
    """查询 PostgreSQL 判断该运行时任务是否已处于终态(用于消费重平衡后的幂等跳过)。"""
    get_fn = getattr(runtime_task_repo, "get", None)
    if not callable(get_fn) or not str(task_id or "").strip():
        return False
    row = get_fn(task_id)
    if inspect.isawaitable(row):
        row = await row
    return extract_task_status(row) in TERMINAL_TASK_STATUSES
