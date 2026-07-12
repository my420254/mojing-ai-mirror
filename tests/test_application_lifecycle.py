from __future__ import annotations

import asyncio
import unittest

from Mojing.runtime.hosting import ApplicationLifecycle, ManagedTaskWorker, WorkerBundle


class _Worker:
    def __init__(self) -> None:
        self.runs = 0
        self.stops = 0

    async def run(self) -> None:
        self.runs += 1
        await asyncio.Event().wait()

    def stop(self) -> None:
        self.stops += 1


class _Publisher:
    def __init__(self) -> None:
        self.starts = 0
        self.shutdowns = 0

    def start(self) -> None:
        self.starts += 1

    def shutdown(self) -> None:
        self.shutdowns += 1


class _Consumer:
    topic = "status-topic"

    def __init__(self) -> None:
        self.runs = 0
        self.stops = 0
        self.shutdowns = 0

    async def run_forever(self) -> None:
        self.runs += 1
        await asyncio.Event().wait()

    def stop(self) -> None:
        self.stops += 1

    def shutdown(self) -> None:
        self.shutdowns += 1


class _Cron:
    def __init__(self) -> None:
        self.starts = 0
        self.stops = 0

    def start(self) -> None:
        self.starts += 1

    async def stop(self) -> None:
        self.stops += 1


class _Db:
    def __init__(self) -> None:
        self.closes = 0

    async def close(self) -> None:
        self.closes += 1


class ApplicationLifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def test_start_and_stop_all_resources_once(self) -> None:
        worker = _Worker()
        publisher = _Publisher()
        consumer = _Consumer()
        cron = _Cron()
        db = _Db()
        lifecycle = ApplicationLifecycle(
            db=db,
            workers=WorkerBundle([ManagedTaskWorker("worker-test", worker)]),
            cron_scheduler=cron,
            mq_publishers=[publisher],
            mq_consumers=[consumer],
        )

        tasks = lifecycle.tasks
        await lifecycle.start()
        await lifecycle.start()
        await asyncio.sleep(0)

        self.assertIs(tasks, lifecycle.tasks)
        self.assertEqual(worker.runs, 1)
        self.assertEqual(publisher.starts, 1)
        self.assertEqual(consumer.runs, 1)
        self.assertEqual(cron.starts, 1)
        self.assertEqual(len(tasks), 2)

        await lifecycle.stop()
        await lifecycle.stop()

        self.assertEqual(worker.stops, 1)
        self.assertEqual(consumer.stops, 1)
        self.assertEqual(consumer.shutdowns, 1)
        self.assertEqual(publisher.shutdowns, 1)
        self.assertEqual(cron.stops, 1)
        self.assertEqual(db.closes, 1)
        self.assertEqual(tasks, [])

    async def test_closed_lifecycle_cannot_restart(self) -> None:
        lifecycle = ApplicationLifecycle(db=_Db(), workers=WorkerBundle([]))
        await lifecycle.stop()

        with self.assertRaisesRegex(RuntimeError, "already closed"):
            await lifecycle.start()


if __name__ == "__main__":
    unittest.main()
