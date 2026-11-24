"""Mojing 全量后台常驻资源的统一启停生命周期注册表与优雅关闭管理器。"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from loguru import logger

from Mojing.runtime.hosting.workers import WorkerBundle


class ApplicationLifecycle:
    def __init__(
        self,
        *,
        db: Any,
        workers: WorkerBundle,
        cron_scheduler: Any | None = None,
        mq_publishers: list[Any] | None = None,
        mq_consumers: list[Any] | None = None,
        managed_services: list[Any] | None = None,
    ) -> None:
        self._db = db
        self._workers = workers
        self._cron_scheduler = cron_scheduler
        self._mq_publishers = list(mq_publishers or [])
        self._mq_consumers = list(mq_consumers or [])
        self._managed_services = list(managed_services or [])
        self._worker_tasks: list[asyncio.Task] = []
        self._consumer_tasks: list[asyncio.Task] = []
        self._started = False
        self._closed = False

    async def start(self) -> None:
        if self._started:
            return
        if self._closed:
            raise RuntimeError("application lifecycle is already closed")
        role = os.getenv("AGENT_ROLE", "all").strip().lower()
        should_run_background = role in ("all", "worker")

        try:
            for publisher in self._mq_publishers:
                publisher.start()
            if self._cron_scheduler is not None and should_run_background:
                self._cron_scheduler.start()
            if should_run_background:
                for service in self._managed_services:
                    start = getattr(service, "start", None)
                    if callable(start):
                        start()
                self._worker_tasks.extend(
                    asyncio.create_task(item.worker.run(), name=item.name)
                    for item in self._workers.items
                )
                self._consumer_tasks.extend(
                    asyncio.create_task(
                        consumer.run_forever(), name=f"kafka-{consumer.topic}"
                    )
                    for consumer in self._mq_consumers
                )
            self._started = True
            logger.info(
                "Application lifecycle started (role={}): workers={} mq_consumers={} mq_publishers={}",
                role,
                len(self._worker_tasks),
                len(self._consumer_tasks),
                len(self._mq_publishers),
            )
        except Exception:
            await self.stop()
            raise

    async def stop(self) -> None:
        if self._closed:
            return
        for consumer in self._mq_consumers:
            try:
                consumer.stop()
            except Exception as exc:
                logger.warning("MQ consumer stop failed: {}", exc)
        for item in self._workers.items:
            item.worker.stop()
        for task in self._worker_tasks:
            task.cancel()
        if self._worker_tasks:
            await asyncio.gather(*self._worker_tasks, return_exceptions=True)
            self._worker_tasks.clear()
        if self._consumer_tasks:
            await asyncio.gather(*self._consumer_tasks, return_exceptions=True)
            self._consumer_tasks.clear()
        if self._cron_scheduler is not None:
            await self._cron_scheduler.stop()
        for consumer in self._mq_consumers:
            try:
                consumer.shutdown()
            except Exception as exc:
                logger.warning("MQ consumer shutdown failed: {}", exc)
        for publisher in self._mq_publishers:
            try:
                publisher.shutdown()
            except Exception as exc:
                logger.warning("MQ publisher shutdown failed: {}", exc)
        for service in reversed(self._managed_services):
            stop = getattr(service, "stop", None)
            if not callable(stop):
                continue
            try:
                await stop()
            except Exception as exc:
                logger.warning("Managed service stop failed: {}", exc)
        await self._db.close()
        self._started = False
        self._closed = True
        logger.info("Application lifecycle stopped")


__all__ = ["ApplicationLifecycle"]
