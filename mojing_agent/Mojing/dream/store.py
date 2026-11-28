from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import replace

from Mojing.dream.protocol import (
    DreamArtifact,
    DreamCandidate,
    DreamJob,
    DreamStatus,
    now_ms,
)


class DreamStore(ABC):

    @abstractmethod
    async def save_candidate(self, candidate: DreamCandidate) -> None:
        ...

    @abstractmethod
    async def update_candidate_status(
        self,
        candidate_id: str,
        status: DreamStatus,
        *,
        updated_at_ms: int | None = None,
    ) -> None:
        ...

    @abstractmethod
    async def save_job(self, job: DreamJob) -> None:
        ...

    @abstractmethod
    async def get_job(self, job_id: str) -> DreamJob | None:
        ...

    @abstractmethod
    async def update_job_status(
        self,
        job_id: str,
        status: DreamStatus,
        *,
        last_error: str | None = None,
        queued_at_ms: int | None = None,
        started_at_ms: int | None = None,
        completed_at_ms: int | None = None,
    ) -> None:
        ...

    @abstractmethod
    async def save_artifacts(self, artifacts: list[DreamArtifact]) -> None:
        ...

    async def list_jobs(
        self,
        *,
        statuses: set[DreamStatus] | None = None,
        limit: int = 10,
    ) -> list[DreamJob]:
        del statuses, limit
        return []

    @abstractmethod
    async def running_scope_keys(self) -> set[str]:
        ...

    @abstractmethod
    async def last_succeeded_at_ms(self, scope_key: str) -> int | None:
        ...
