"""面向 Mojing 主智能体的按轮次动态工具注册表(ToolRegistry)装配工厂。"""

from __future__ import annotations

from collections.abc import Callable
import copy
from typing import TYPE_CHECKING

from Mojing.agent.shared.capabilities import AgentCapabilities
from Mojing.journey.stages import DEFAULT_JOURNEY_STAGE
from Mojing.tools.base import Tool
from Mojing.tools.registry import ToolRegistry


def clone_tool_for_context(tool: Tool) -> Tool:
    """执行工具实例浅拷贝，确保单轮并发请求绑定独立租户与会话上下文而不互相污染。

    入参说明:
        tool: 待克隆的基础工具实例，类型为 Tool。

    返回值:
        返回浅拷贝后的独立 Tool 实例。

    生产考量: 优先调用工具自定义 clone_for_context，回退至 copy.copy，并防止误返回原实例引发并发竞态。
    """
    cloner = getattr(tool, "clone_for_context", None)
    cloned = cloner() if callable(cloner) else copy.copy(tool)
    if cloned is tool:
        raise RuntimeError(
            f"Tool '{tool.name}' clone_for_context returned the original instance"
        )
    return cloned

if TYPE_CHECKING:
    from Mojing.harness.tool_gates import ToolLifecycle
    from Mojing.runtime.services import RuntimeServices
    from Mojing.services.skin_processor import SkinProcessorProfileService
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
    from Mojing.tools.catalog import ToolAvailabilityState, ToolExposureState
    from Mojing.tools.invocation import ToolInvocationStore


class MojingToolRegistryFactory:
    """为 Mojing 构建单轮次隔离的 ''ToolRegistry'' 工具注册表实例。

    ''MainAgent'' 负责外层提示词与上下文治理框架；本工厂负责业务规则层的工具裁剪与装配——
    决定特定回合画像下暴露哪些工具，以及挂载哪些前置生命周期门禁。
    """

    def __init__(
        self,
        *,
        base_registry: ToolRegistry,
        tool_factories: list[Callable[[str], Tool]] | None = None,
        device_tool_factories: list[Callable[[str], Tool]] | None = None,
        staged_tool_factories: list[tuple[frozenset[str], Callable[[str], Tool]]]
        | None = None,
        document_repo: DocumentRepository | None = None,
        image_repo: ImageRepository | None = None,
        runtime_task_repo: RuntimeTaskRepository | None = None,
        skin_profile_repo: SkinProcessorProfileService | None = None,
        tool_invocation_store: ToolInvocationStore | None = None,
        redis_client: object | None = None,
    ) -> None:
        self._base_registry = base_registry
        self._tool_factories = tool_factories or []
        self._device_tool_factories = device_tool_factories or []
        self._staged_tool_factories = staged_tool_factories or []
        self._document_repo = document_repo
        self._image_repo = image_repo
        self._runtime_task_repo = runtime_task_repo
        self._skin_profile_repo = skin_profile_repo
        self._tool_invocation_store = tool_invocation_store
        self._redis_client = redis_client

    def make_tool_registry(
        self,
        tenant_key: str,
        stage: str = DEFAULT_JOURNEY_STAGE,
        capabilities: AgentCapabilities | None = None,
        *,
        tool_lifecycle: ToolLifecycle | None = None,
        runtime_services: RuntimeServices | None = None,
        invocation_store: ToolInvocationStore | None = None,
        exposure_state: ToolExposureState | None = None,
        availability_state: ToolAvailabilityState | None = None,
    ) -> ToolRegistry:
        """为指定租户单次对话回合装配 ''ToolRegistry''。

        无状态基础工具跨请求直接复用；有状态上下文工具必须通过工厂函数现用现建，
        以确保每位租户的每轮请求拥有严格隔离的服务端上下文绑定。
        """
        from Mojing.tools.catalog import ToolExposureState

        capabilities = capabilities or AgentCapabilities()
        effective_exposure = (
            exposure_state if exposure_state is not None else ToolExposureState()
        )
        registry = ToolRegistry(
            runtime_services=runtime_services or self._base_registry.runtime_services,
            tool_lifecycle=tool_lifecycle,
            invocation_store=invocation_store or self._tool_invocation_store,
            exposure_state=effective_exposure,
            availability_state=availability_state,
            tool_cache=getattr(self._base_registry, "tool_cache", None),
        )
        if (
            hasattr(self._base_registry, "_execution_runtime")
            and self._base_registry._execution_runtime is not None
        ):
            registry._execution_runtime._write_idempotency_ledger = (
                self._base_registry._execution_runtime._write_idempotency_ledger
            )
        for tool in self._base_registry.tools:
            registry.register(clone_tool_for_context(tool))
        for factory in self._tool_factories:
            registry.register(factory(tenant_key))
        if capabilities.device_enabled:
            for factory in self._device_tool_factories:
                registry.register(factory(tenant_key))
        for allowed_stages, factory in self._staged_tool_factories:
            if stage in allowed_stages:
                registry.register(factory(tenant_key))
        return registry

    def make_tool_lifecycle(self) -> ToolLifecycle:
        from Mojing.harness.readiness import (
            DeepReportReadiness,
            ImageAnalysisReadiness,
            SkinDiaryGenerationReadiness,
        )
        from Mojing.harness.tool_gates import (
            DeepReportGate,
            ImageAnalysisGate,
            SkinDiaryGenerationGate,
            ToolLifecycle,
            TurnDuplicateToolCallGate,
        )
        from Mojing.infra.daily_quota_ledger import DailyQuotaService

        image_analysis_readiness = ImageAnalysisReadiness(
            image_repo=self._image_repo,
            document_repo=self._document_repo,
            runtime_task_repo=self._runtime_task_repo,
            skin_profile_repo=self._skin_profile_repo,
        )
        eff_redis = self._redis_client
        if eff_redis is None and self._runtime_task_repo is not None:
            eff_redis = getattr(self._runtime_task_repo, "_redis", None)
        image_analysis_readiness._quota_service = DailyQuotaService(
            redis_client=eff_redis
        )
        deep_report_readiness = DeepReportReadiness(
            document_repo=self._document_repo,
            image_repo=self._image_repo,
            skin_profile_repo=self._skin_profile_repo,
            image_analysis_readiness=image_analysis_readiness,
            runtime_task_repo=self._runtime_task_repo,
        )
        skin_diary_generation_readiness = SkinDiaryGenerationReadiness(
            runtime_task_repo=self._runtime_task_repo,
            image_analysis_readiness=image_analysis_readiness,
        )
        return ToolLifecycle(
            before_tool_hooks=[
                TurnDuplicateToolCallGate(),
                ImageAnalysisGate(image_analysis_readiness),
                DeepReportGate(deep_report_readiness),
                SkinDiaryGenerationGate(skin_diary_generation_readiness),
            ]
        )
