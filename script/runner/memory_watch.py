from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Callable

from Mojing.storage.memory_repo import MySQLMemory


@dataclass
class MemoryWatch:
    log: Any
    tenant_key: str
    phase: str = "setup"
    store_count: int = 0
    delete_count: int = 0
    events: list[str] = field(default_factory=list)
    _original_store: Callable[..., Any] | None = None
    _original_delete: Callable[..., Any] | None = None

    def set_phase(self, phase: str) -> None:
        self.phase = str(phase or "").strip() or "unknown"

    def summary_line(self) -> str:
        return (
            "MEMORY WATCH SUMMARY "
            f"store={self.store_count} delete={self.delete_count} events={len(self.events)}"
        )

    def uninstall(self) -> None:
        if self._original_store is not None:
            MySQLMemory.store = self._original_store  # type: ignore[method-assign]
            self._original_store = None
        if self._original_delete is not None:
            MySQLMemory.delete = self._original_delete  # type: ignore[method-assign]
            self._original_delete = None

    def _matches(self, memory: MySQLMemory) -> bool:
        return str(getattr(memory, "_tenant_key", "") or "") == self.tenant_key

    def _write(self, line: str) -> None:
        self.events.append(line)
        self.log.write(line)


def install_memory_watch(log: Any, *, tenant_key: str) -> MemoryWatch:
    watch = MemoryWatch(log=log, tenant_key=str(tenant_key or "").strip())
    original_store = MySQLMemory.store
    original_delete = MySQLMemory.delete
    watch._original_store = original_store
    watch._original_delete = original_delete

    async def watched_store(
        self: MySQLMemory,
        key: str,
        content: str,
        *,
        description: str = "",
        metadata: dict | None = None,
    ) -> Any:
        result = await original_store(
            self,
            key,
            content,
            description=description,
            metadata=metadata,
        )
        if watch._matches(self):
            watch.store_count += 1
            source = str(getattr(self, "_source", "") or "")
            desc = _compact(description, 120)
            watch._write(
                "MEMORY WATCH "
                f"phase={watch.phase} action=store source={source} topic={key!r} "
                f"desc={desc!r} content_chars={len(str(content or ''))}"
            )
        return result

    async def watched_delete(self: MySQLMemory, key: str) -> Any:
        result = await original_delete(self, key)
        if watch._matches(self):
            watch.delete_count += 1
            source = str(getattr(self, "_source", "") or "")
            watch._write(
                "MEMORY WATCH "
                f"phase={watch.phase} action=delete source={source} topic={key!r}"
            )
        return result

    _assert_async(original_store, "MySQLMemory.store")
    _assert_async(original_delete, "MySQLMemory.delete")
    MySQLMemory.store = watched_store  # type: ignore[method-assign]
    MySQLMemory.delete = watched_delete  # type: ignore[method-assign]
    return watch


def _compact(value: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(limit - 3, 0)] + "..."


def _assert_async(func: Callable[..., Any], name: str) -> None:
    if not inspect.iscoroutinefunction(func):
        raise TypeError(f"{name} must be async")
