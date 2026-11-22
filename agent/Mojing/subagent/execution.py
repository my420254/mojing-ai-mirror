"""受治理子智能体运行的执行适配器接口与能力路由器。"""

from __future__ import annotations

from typing import Protocol

from Mojing.subagent.definition import SubagentDefinition, SubagentKind
from Mojing.subagent.registry import SubagentRegistry
from Mojing.subagent.runtime import SubagentRunRequest, SubagentRunResult


class SubagentExecutionAdapter(Protocol):
    """针对其支持能力定义执行一次具体的子智能体运行。"""

    def supports(self, definition: SubagentDefinition) -> bool:
        ...

    async def execute(
        self,
        request: SubagentRunRequest,
        definition: SubagentDefinition,
    ) -> SubagentRunResult:
        ...


class SubagentExecutionRouter:
    """将子智能体运行请求路由至首个声明支持该能力定义的执行适配器。"""

    def __init__(
        self,
        *,
        registry: SubagentRegistry,
        adapters: list[SubagentExecutionAdapter],
    ) -> None:
        self._registry = registry
        self._adapters = list(adapters)

    async def __call__(self, request: SubagentRunRequest) -> SubagentRunResult:
        definition = self._registry.require(request.subagent_name)
        for adapter in self._adapters:
            if adapter.supports(definition):
                return await adapter.execute(request, definition)
        return SubagentRunResult.skipped(
            request.run_id,
            summary=f"no subagent execution adapter for kind={definition.kind} name={definition.name}",
        )


class UnsupportedSubagentExecutionAdapter:
    """面向尚未完成接入的子智能体类型的显式占位降级适配器（避免静默忽略）。"""

    def __init__(self, *, kind: SubagentKind, summary: str | None = None) -> None:
        self._kind = kind
        self._summary = summary

    def supports(self, definition: SubagentDefinition) -> bool:
        return definition.kind == self._kind

    async def execute(
        self,
        request: SubagentRunRequest,
        definition: SubagentDefinition,
    ) -> SubagentRunResult:
        return SubagentRunResult.skipped(
            request.run_id,
            summary=self._summary or f"subagent kind is not wired in this runtime: {definition.kind}",
        )

