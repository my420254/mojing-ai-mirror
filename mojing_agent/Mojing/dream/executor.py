from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from Mojing.dream.protocol import DreamJob, DreamResult, DreamStatus, now_ms
from Mojing.dream.store import DreamStore
from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult


class DreamRunner(Protocol):

    async def __call__(self, job: DreamJob) -> DreamResult:
        ...


class DreamExecutor:

    def __init__(
        self,
        *,
        store: DreamStore,
        runner: DreamRunner | Callable[[DreamJob], Awaitable[DreamResult]],
    ) -> None:
        self._store = store
        self._runner = runner

    async def __call__(self, task: TaskEnvelope) -> TaskExecutionResult:
        return await self.execute(task)

    async def drain_ready(
        self,
        *,
        limit: int = 10,
        statuses: set[DreamStatus] | None = None,
    ) -> list[TaskExecutionResult]:
        selected = set(statuses or {"admitted", "queued"})
        jobs = await self._store.list_jobs(statuses=selected, limit=limit)
        results: list[TaskExecutionResult] = []
        for job in jobs:
            if job.status == "admitted":
                await self._store.update_job_status(
                    job.job_id, "queued", queued_at_ms=now_ms()
                )
                job = await self._store.get_job(job.job_id) or job
            results.append(await self.execute(job.to_task_envelope()))
        return results

    async def execute(self, task: TaskEnvelope) -> TaskExecutionResult:
        job = await self._store.get_job(task.task_id)
        if job is None:
            job = DreamJob.from_task_envelope(task)
            await self._store.save_job(job)

        await self._store.update_job_status(
            job.job_id, "running", started_at_ms=now_ms()
        )
        try:
            result = await self._runner(job)
        except Exception as exc:
            error = str(exc) or exc.__class__.__name__
            await self._store.update_job_status(
                job.job_id,
                "failed",
                last_error=error,
                completed_at_ms=now_ms(),
            )
            return TaskExecutionResult.failed(error, summary="dream failed")

        if result.artifacts:
            await self._store.save_artifacts(result.artifacts)

        if result.status == "succeeded":
            await self._store.update_job_status(
                job.job_id,
                "succeeded",
                completed_at_ms=result.completed_at_ms,
            )
            return TaskExecutionResult.succeeded(
                summary=result.summary or "dream succeeded",
                details=result.to_dict(),
            )

        if result.status == "skipped":
            await self._store.update_job_status(
                job.job_id,
                "skipped",
                completed_at_ms=result.completed_at_ms,
            )
            return TaskExecutionResult.noop(
                summary=result.summary or "dream skipped",
                details=result.to_dict(),
            )

        error = result.last_error or result.summary or "dream failed"
        await self._store.update_job_status(
            job.job_id,
            "failed",
            last_error=error,
            completed_at_ms=result.completed_at_ms,
        )
        return TaskExecutionResult.failed(
            error,
            summary=result.summary or "dream failed",
            details=result.to_dict(),
        )
