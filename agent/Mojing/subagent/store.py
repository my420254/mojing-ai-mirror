"""子智能体运行时状态存储协议与进程内内存实现。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from Mojing.subagent.runtime import (
    SubagentArtifact,
    SubagentRunRequest,
    SubagentRunResult,
    SubagentRunStatus,
)


class SubagentRunStore(ABC):
    """受治理子智能体运行记录的持久化仓储抽象协议。"""

    @abstractmethod
    async def save_run(
        self,
        request: SubagentRunRequest,
        *,
        runtime_task_id: str | None = None,
    ) -> None: ...

    @abstractmethod
    async def get_run(self, run_id: str) -> SubagentRunRequest | None: ...

    @abstractmethod
    async def update_run_status(
        self,
        run_id: str,
        status: SubagentRunStatus,
        *,
        summary: str | None = None,
        last_error: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None: ...

    @abstractmethod
    async def complete_run(self, result: SubagentRunResult) -> None: ...

    @abstractmethod
    async def save_artifacts(self, artifacts: list[SubagentArtifact]) -> None: ...

    async def list_runs(
        self,
        *,
        statuses: set[SubagentRunStatus] | None = None,
        limit: int = 10,
    ) -> list[SubagentRunRequest]:
        """返回已就绪、可供框架托管消费排空的待执行运行记录列表。

        持久化数据库实现应重写本方法以利用索引查询；默认实现用于保持对历史自定义存储的源码兼容。
        """
        del statuses, limit
        return []

    async def running_scope_keys(self) -> set[str]:
        """返回当前正处于活跃运行中的作用域键集合，供并发准入与防重策略检查。"""
        return set()


class InMemorySubagentRunStore(SubagentRunStore):
    """面向单元测试、SDK 演示及单机局部运行时的轻量级内存子智能体运行存储。"""

    def __init__(self) -> None:
        self.runs: dict[str, SubagentRunRequest] = {}
        self.runtime_task_ids: dict[str, str] = {}
        self.results: dict[str, SubagentRunResult] = {}
        self.artifacts: dict[str, SubagentArtifact] = {}
        self.status_metadata: dict[str, dict[str, Any]] = {}

    async def save_run(
        self,
        request: SubagentRunRequest,
        *,
        runtime_task_id: str | None = None,
    ) -> None:
        self.runs[request.run_id] = request
        if runtime_task_id:
            self.runtime_task_ids[request.run_id] = runtime_task_id

    async def get_run(self, run_id: str) -> SubagentRunRequest | None:
        return self.runs.get(run_id)

    async def update_run_status(
        self,
        run_id: str,
        status: SubagentRunStatus,
        *,
        summary: str | None = None,
        last_error: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        request = self.runs.get(run_id)
        if request is None:
            return
        self.runs[run_id] = request.with_status(status)
        patch: dict[str, Any] = {}
        if summary is not None:
            patch["summary"] = summary
        if last_error is not None:
            patch["last_error"] = last_error
        if metadata is not None:
            patch["metadata"] = dict(metadata)
        if patch:
            existing = dict(self.status_metadata.get(run_id) or {})
            existing.update(patch)
            self.status_metadata[run_id] = existing

    async def complete_run(self, result: SubagentRunResult) -> None:
        self.results[result.run_id] = result
        await self.update_run_status(
            result.run_id,
            result.status,
            summary=result.summary,
            last_error=result.last_error,
            metadata=result.metadata,
        )
        if result.artifacts:
            await self.save_artifacts(result.artifacts)

    async def save_artifacts(self, artifacts: list[SubagentArtifact]) -> None:
        for artifact in artifacts:
            self.artifacts[artifact.artifact_id] = artifact

    async def list_runs(
        self,
        *,
        statuses: set[SubagentRunStatus] | None = None,
        limit: int = 10,
    ) -> list[SubagentRunRequest]:
        selected = set(statuses or {"admitted"})
        runs = [run for run in self.runs.values() if run.status in selected]
        runs.sort(key=lambda run: run.created_at_ms)
        return runs[: max(0, int(limit or 0))]

    async def running_scope_keys(self) -> set[str]:
        return {
            run.scope_key
            for run in self.runs.values()
            if run.status in {"admitted", "running"}
        }
