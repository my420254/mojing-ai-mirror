from __future__ import annotations

import unittest

from simpleclaw.dream import (
    DreamAdmissionContext,
    DreamArtifact,
    DreamCandidate,
    DreamExecutor,
    DreamResult,
    DreamScheduler,
    InMemoryDreamStore,
)


class _Runtime:
    def __init__(self) -> None:
        self.tasks = []
        self.summaries = []

    async def submit_task(self, task, *, summary=None):
        self.tasks.append(task)
        self.summaries.append(summary)
        return "queue-1"


class DreamRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_denies_when_session_busy(self) -> None:
        store = InMemoryDreamStore()
        scheduler = DreamScheduler(store=store)
        candidate = DreamCandidate(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
            trigger="memory_threshold",
            reason="memory has enough deltas",
        )

        result = await scheduler.schedule(
            candidate,
            context=DreamAdmissionContext(session_busy=True),
        )

        self.assertFalse(result.decision.allowed)
        self.assertEqual(result.decision.reason, "session_busy")
        self.assertEqual(store.candidates[candidate.candidate_id].status, "skipped")
        self.assertEqual(store.jobs, {})

    async def test_admits_and_enqueues_when_idle(self) -> None:
        store = InMemoryDreamStore()
        runtime = _Runtime()
        scheduler = DreamScheduler(store=store, runtime=runtime)
        candidate = DreamCandidate(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
            trigger="idle_session",
            reason="session is idle",
            input_cursor="msg:42",
        )

        result = await scheduler.schedule(candidate)

        self.assertTrue(result.admitted)
        self.assertEqual(result.queue_message_id, "queue-1")
        self.assertEqual(len(runtime.tasks), 1)
        self.assertEqual(runtime.tasks[0].task_type, "dream")
        self.assertEqual(runtime.tasks[0].scope_key, "dream:tenant-1:main:tenant-1:default")
        self.assertEqual(runtime.tasks[0].payload["input_cursor"], "msg:42")
        self.assertEqual(store.candidates[candidate.candidate_id].status, "superseded")
        self.assertEqual(store.jobs[result.job.job_id].status, "queued")  # type: ignore[union-attr]

    async def test_executor_persists_artifacts_and_marks_succeeded(self) -> None:
        store = InMemoryDreamStore()
        candidate = DreamCandidate(
            tenant_key="tenant-1",
            session_key="main:tenant-1",
            trigger="manual",
            reason="manual dream",
        )
        scheduled = await DreamScheduler(store=store).schedule(
            candidate,
            context=DreamAdmissionContext(force=True),
        )
        job = scheduled.job
        assert job is not None

        async def runner(job):
            artifact = DreamArtifact(
                job_id=job.job_id,
                artifact_type="memory_summary",
                content="User prefers lightweight routines.",
                status="validated",
            )
            return DreamResult.succeeded(
                job.job_id,
                summary="dream wrote memory summary",
                artifacts=[artifact],
            )

        result = await DreamExecutor(store=store, runner=runner).execute(job.to_task_envelope())

        self.assertEqual(result.status, "succeeded")
        self.assertEqual(store.jobs[job.job_id].status, "succeeded")
        self.assertEqual(len(store.artifacts), 1)
        artifact = next(iter(store.artifacts.values()))
        self.assertEqual(artifact.artifact_type, "memory_summary")
        self.assertEqual(artifact.status, "validated")


if __name__ == "__main__":
    unittest.main()
