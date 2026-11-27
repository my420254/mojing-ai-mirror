from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import Generic, TypeVar

from loguru import logger

T = TypeVar("T")


def _default_max_concurrency() -> int:
    raw = os.getenv("MOJING_MEMORY_COMPRESS_MAX_CONCURRENCY", "8").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 8


def _default_debounce_s() -> float:
    raw = os.getenv("MOJING_MEMORY_COMPRESS_DEBOUNCE_S", "1.5").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 1.5


class TenantTaskCoalescer(Generic[T]):

    def __init__(
        self,
        runner: Callable[[str, T], Awaitable[None]],
        *,
        max_concurrency: int | None = None,
        debounce_s: float | None = None,
        merge_payload: Callable[[T, T], T] | None = None,
        on_error: Callable[[str, Exception], None] | None = None,
    ) -> None:
        self._runner = runner
        self._max_concurrency = (
            max(1, int(max_concurrency))
            if max_concurrency is not None
            else _default_max_concurrency()
        )
        self._debounce_s = (
            max(0.0, float(debounce_s))
            if debounce_s is not None
            else _default_debounce_s()
        )
        self._merge_payload = merge_payload
        self._on_error = on_error
        self._semaphore: asyncio.Semaphore | None = None
        self._bound_loop: asyncio.AbstractEventLoop | None = None
        self._pending_payload: dict[str, T] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._closed = False

    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    @property
    def pending_count(self) -> int:
        return len(self._tasks) + len(self._pending_payload)

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._bound_loop is not loop:
            self._semaphore = asyncio.Semaphore(self._max_concurrency)
            self._bound_loop = loop
        return self._semaphore

    def submit(self, tenant_key: str, payload: T) -> None:
        if self._closed:
            return
        tkey = str(tenant_key or "").strip() or "_default"
        if tkey in self._pending_payload and self._merge_payload is not None:
            self._pending_payload[tkey] = self._merge_payload(
                self._pending_payload[tkey], payload
            )
        else:
            self._pending_payload[tkey] = payload

        existing = self._tasks.get(tkey)
        if existing is not None and not existing.done():
            return

        loop = asyncio.get_running_loop()
        task = loop.create_task(self._run_tenant_loop(tkey))
        self._tasks[tkey] = task

    async def _run_tenant_loop(self, tenant_key: str) -> None:
        sem = self._get_semaphore()
        try:
            while tenant_key in self._pending_payload and not self._closed:
                if self._debounce_s > 0:
                    await asyncio.sleep(self._debounce_s)
                if tenant_key not in self._pending_payload or self._closed:
                    break
                payload = self._pending_payload.pop(tenant_key)
                async with sem:
                    if self._closed:
                        break
                    try:
                        await self._runner(tenant_key, payload)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning(
                            "TenantTaskCoalescer task failed tenant={} err={}: {}",
                            tenant_key,
                            type(exc).__name__,
                            exc,
                        )
                        if self._on_error is not None:
                            self._on_error(tenant_key, exc)
        except asyncio.CancelledError:
            pass
        finally:
            cur = self._tasks.get(tenant_key)
            if cur is asyncio.current_task():
                self._tasks.pop(tenant_key, None)

    async def drain(self) -> None:
        while True:
            pending = [t for t in list(self._tasks.values()) if not t.done()]
            if not pending:
                break
            await asyncio.gather(*pending, return_exceptions=False)

    async def close(self) -> None:
        self._closed = True
        self._pending_payload.clear()
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
