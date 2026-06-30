"""Tool registry assembly for Mojing main agent."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from simpleclaw.tools.base import Tool
from simpleclaw.tools.registry import ToolRegistry

from Mojing.agent.shared.capabilities import AgentCapabilities
from Mojing.journey.stages import DEFAULT_JOURNEY_STAGE

if TYPE_CHECKING:
    from Mojing.storage.deep_report_repo import DeepReportRepository
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
    from Mojing.storage.skin_profile_repo import SkinProfileRepository
    from simpleclaw.harness.lifecycle import ToolLifecycle
    from simpleclaw.tools.invocation import ToolInvocationStore


class MojingToolRegistryFactory:
    """Build per-turn ToolRegistry instances for Mojing.

    MainAgent owns the broader prompt/context harness; this factory owns the
    business rules for which tools are present and which lifecycle gates wrap
    them for a specific turn profile.
    """

    def __init__(
        self,
        *,
        base_registry: ToolRegistry,
        tool_factories: list[Callable[[str], Tool]] | None = None,
        device_tool_factories: list[Callable[[str], Tool]] | None = None,
        staged_tool_factories: list[tuple[frozenset[str], Callable[[str], Tool]]] | None = None,
        document_repo: "DocumentRepository | None" = None,
        image_repo: "ImageRepository | None" = None,
        runtime_task_repo: "RuntimeTaskRepository | None" = None,
        deep_report_repo: "DeepReportRepository | None" = None,
        skin_profile_repo: "SkinProfileRepository | None" = None,
        tool_invocation_store: "ToolInvocationStore | None" = None,
    ) -> None:
        self._base_registry = base_registry
        self._tool_factories = tool_factories or []
        self._device_tool_factories = device_tool_factories or []
        self._staged_tool_factories = staged_tool_factories or []
        self._document_repo = document_repo
        self._image_repo = image_repo
        self._runtime_task_repo = runtime_task_repo
        self._deep_report_repo = deep_report_repo
        self._skin_profile_repo = skin_profile_repo
        self._tool_invocation_store = tool_invocation_store

    def make_tool_registry(
        self,
        tenant_key: str,
        stage: str = DEFAULT_JOURNEY_STAGE,
        capabilities: AgentCapabilities | None = None,
        *,
        tool_lifecycle: "ToolLifecycle | None" = None,
    ) -> ToolRegistry:
        """Build ToolRegistry for a tenant turn.

        Base tools are reused as-is. Contextual tools must be created from
        factories so each tenant turn gets its own context binding.
        """
        capabilities = capabilities or AgentCapabilities()
        registry = ToolRegistry(
            runtime_services=self._base_registry.runtime_services,
            tool_lifecycle=tool_lifecycle,
            invocation_store=self._tool_invocation_store,
        )
        for tool in self._base_registry.tools:
            if hasattr(tool, "set_context"):
                raise ValueError(
                    f"Contextual base tool '{tool.name}' must be registered via tool_factories"
                )
            registry.register(tool)
        for factory in self._tool_factories:
            registry.register(factory(tenant_key))
        if capabilities.device_enabled:
            for factory in self._device_tool_factories:
                registry.register(factory(tenant_key))
        for allowed_stages, factory in self._staged_tool_factories:
            if stage in allowed_stages:
                registry.register(factory(tenant_key))
        return registry

    def make_tool_lifecycle(self) -> "ToolLifecycle":
        from simpleclaw.harness.lifecycle import ToolLifecycle
        from Mojing.harness.readiness import (
            DeepReportReadiness,
            HistoricalImageReadiness,
            ImageAnalysisReadiness,
            SkinDiaryGenerationReadiness,
        )
        from Mojing.harness.tool_gates import (
            DeepReportGate,
            HistoricalImageGate,
            SkinDiaryGenerationGate,
        )

        image_analysis_readiness = ImageAnalysisReadiness(
            image_repo=self._image_repo,
            document_repo=self._document_repo,
            runtime_task_repo=self._runtime_task_repo,
            skin_profile_repo=self._skin_profile_repo,
        )
        deep_report_readiness = DeepReportReadiness(
            document_repo=self._document_repo,
            image_repo=self._image_repo,
            skin_profile_repo=self._skin_profile_repo,
            image_analysis_readiness=image_analysis_readiness,
            runtime_task_repo=self._runtime_task_repo,
            deep_report_repo=self._deep_report_repo,
        )
        historical_image_readiness = HistoricalImageReadiness(image_repo=self._image_repo)
        skin_diary_generation_readiness = SkinDiaryGenerationReadiness(
            runtime_task_repo=self._runtime_task_repo,
        )
        return ToolLifecycle(before_tool_hooks=[
            HistoricalImageGate(historical_image_readiness),
            DeepReportGate(deep_report_readiness),
            SkinDiaryGenerationGate(skin_diary_generation_readiness),
        ])
