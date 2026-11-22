"""受治理子智能体运行的通用回调驱动执行适配器。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from Mojing.subagent.runtime import (
    SubagentRunRequest,
    SubagentRunResult,
    SubagentRunStatus,
)
from Mojing.subagent.store import SubagentRunStore


class SubagentRunHandler(Protocol):
    async def __call__(self, request: SubagentRunRequest) -> SubagentRunResult:
        ...


class SubagentRunExecutor:
    """借助业务应用注入的具体处理器执行受治理的子智能体任务。

    框架层统一掌控状态生命周期流转与产出物持久化；注入的应用处理器则负责
    具体的业务执行逻辑（例如加载会话历史、构建上下文、驱动 ReactLoop 并返回 ``SubagentRunResult``）。
    """

    def __init__(
        self,
        *,
        store: SubagentRunStore,
        runner: SubagentRunHandler | Callable[[SubagentRunRequest], Awaitable[SubagentRunResult]],
    ) -> None:
        self._store = store
        self._runner = runner

    async def execute(self, request_or_run_id: SubagentRunRequest | str) -> SubagentRunResult:
        if isinstance(request_or_run_id, SubagentRunRequest):
            request = request_or_run_id
            existing = await self._store.get_run(request.run_id)
            if existing is None:
                await self._store.save_run(request)
            else:
                request = existing
        else:
            request = await self._store.get_run(str(request_or_run_id))
            if request is None:
                return SubagentRunResult.failed(str(request_or_run_id), "subagent run not found")

        await self._store.update_run_status(request.run_id, "running")
        try:
            result = await self._runner(request)
        except Exception as exc:
            error = str(exc) or exc.__class__.__name__
            result = SubagentRunResult.failed(request.run_id, error, summary="subagent run failed")

        await self._store.complete_run(result)
        return result

    async def drain_ready(
        self,
        *,
        limit: int = 10,
        statuses: set[SubagentRunStatus] | None = None,
    ) -> list[SubagentRunResult]:
        """从持久化存储直接抽取已准入（Admitted）的子智能体运行记录并推进执行。"""
        runs = await self._store.list_runs(statuses=set(statuses or {"admitted"}), limit=limit)
        results: list[SubagentRunResult] = []
        for run in runs:
            results.append(await self.execute(run))
        return results

