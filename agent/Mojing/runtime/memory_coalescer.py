"""面向高并发场景的按租户去抖合并（Debounce/Coalescing）与全局有界并发控制器。

解决“万级用户同时结束对话触发记忆提取 / 档案归档时，无界 `asyncio.create_task`
打爆在线事件循环、ONNX CPU 线程、PG 连接池与 LLM RPM 限流”的架构风险：
1. **按 ``tenant_key`` 防抖合并**：同一租户在防抖窗口期内连续触发多轮信号时，只保留并合并为最后一次待执行载荷；
2. **执行中脏标记重调度**：若某租户任务正在执行期间又收到新信号，结束后自动按防抖窗口再补跑一次，保证状态最终一致；
3. **全局有界并发信号量**：严格限制全进程同时处于运行态的记忆压缩/归档协程数，超限任务平滑排队削峰；
4. **明确失败可观测性**：单项失败只记录告警日志并回调 ``on_error``，绝不静默吞错或拖垮其他租户。
"""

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
    """按 ``tenant_key`` 合并突发信号并施加全局有界并发上限的异步任务调度器。"""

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
        """提交租户任务信号；同租户在等待窗口或运行期间的新信号自动折叠为最新一次。"""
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
            pass  # close() 主动停止合并器时的预期取消收敛
        finally:
            cur = self._tasks.get(tenant_key)
            if cur is asyncio.current_task():
                self._tasks.pop(tenant_key, None)

    async def drain(self) -> None:
        """等待所有在途及合并排队的租户任务执行收敛完毕。"""
        while True:
            pending = [t for t in list(self._tasks.values()) if not t.done()]
            if not pending:
                break
            await asyncio.gather(*pending, return_exceptions=False)

    async def close(self) -> None:
        """优雅关闭：拒绝新信号并取消尚未执行完毕的协调任务。"""
        self._closed = True
        self._pending_payload.clear()
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
