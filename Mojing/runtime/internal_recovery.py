"""Agent 内部轻量异步任务基于 PostgreSQL agent_runtime_tasks 的启动与周期崩溃自愈服务。"""

from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger

from Mojing.runtime.outbox import OUTBOX_TASK_TYPES

_EXCLUDED_TASK_TYPES: tuple[str, ...] = (
    *OUTBOX_TASK_TYPES,
    "subagent_dispatch",
    "dead_letter",
)


class InternalTaskRecoveryService:
    """在启动阶段与后台周期巡检中扫描 PG 残留内部任务并幂等重放入进程内异步队列。"""

    def __init__(
        self,
        *,
        repo: Any,
        task_queue: Any,
        interval_s: float = 60.0,
        periodic_queued_min_age_s: float = 60.0,
        running_stale_s: float = 300.0,
    ) -> None:
        self._repo = repo
        self._queue = task_queue
        self._interval_s = max(10.0, float(interval_s or 60.0))
        self._periodic_queued_min_age_s = max(10.0, float(periodic_queued_min_age_s or 60.0))
        self._running_stale_s = max(30.0, float(running_stale_s or 300.0))
        self._task: asyncio.Task[None] | None = None
        self._stopped = False

    async def sweep_once(self, *, is_startup: bool = False) -> int:
        claim_fn = getattr(self._repo, "claim_recoverable_internal_tasks", None)
        if not callable(claim_fn):
            return 0
        envelopes = await claim_fn(
            excluded_task_types=_EXCLUDED_TASK_TYPES,
            queued_min_age_s=0.0 if is_startup else self._periodic_queued_min_age_s,
            running_stale_s=60.0 if is_startup else self._running_stale_s,
            limit=200,
        )
        recovered = 0
        enqueue_if_absent = getattr(self._queue, "enqueue_if_absent", None)
        for env in envelopes:
            if callable(enqueue_if_absent):
                qid = await enqueue_if_absent(env)
                if qid is None:
                    continue
            else:
                if hasattr(self._queue, "has_pending") and self._queue.has_pending(env.task_id):
                    continue
                await self._queue.enqueue(env)
            recovered += 1
        if recovered > 0:
            logger.info(
                "InternalTaskRecoveryService recovered {} internal task(s) (startup={})",
                recovered,
                is_startup,
            )
        return recovered

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self._task = asyncio.create_task(self._run_loop(), name="internal-task-recovery")

    async def stop(self) -> None:
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run_loop(self) -> None:
        try:
            await self.sweep_once(is_startup=True)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("InternalTaskRecoveryService startup sweep failed: {}", exc)

        while not self._stopped:
            try:
                await asyncio.sleep(self._interval_s)
                await self.sweep_once(is_startup=False)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("InternalTaskRecoveryService periodic sweep failed: {}", exc)


__all__ = ["InternalTaskRecoveryService"]
