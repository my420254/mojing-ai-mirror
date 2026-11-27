"""Mojing 应用容器与核心组合根：集中管理基础设施、会话、Agent 与后台服务的装配。"""

from __future__ import annotations

from dataclasses import dataclass, field

from Mojing.agent.main.main_agent import MainAgent
from Mojing.api.composition.agents import build_agents
from Mojing.api.composition.background import build_background
from Mojing.api.composition.bindings import BindingHandle
from Mojing.api.composition.delivery import DeliveryBundle
from Mojing.api.composition.infrastructure import build_infrastructure
from Mojing.api.composition.sessions import build_sessions
from Mojing.api.session_ingress import (
    MainSessionIngressCoordinator,
    UserTurnExecutionContext,
)
from Mojing.llm.volcengine_chat_model import VolcengineChatModel
from Mojing.runtime.hosting import ApplicationLifecycle
from Mojing.runtime.scope_lock import ScopeLockRegistry
from Mojing.runtime.services import RuntimeServices
from Mojing.services.skin_processor import SkinProcessorProfileService
from Mojing.services.skincare_cabinet import SkincareCabinetServiceClient
from Mojing.storage.action_usage_repo import ActionUsageRepository
from Mojing.storage.document_repo import DocumentRepository
from Mojing.storage.dream_repo import DreamRepository
from Mojing.storage.hardware_ownership_repo import HardwareOwnershipRepository
from Mojing.storage.image_repo import ImageRepository
from Mojing.storage.llm_cache_repo import LLMCacheRepository
from Mojing.storage.memory_ledger_repo import MemoryLedgerRepository
from Mojing.storage.obligation_repo import ObligationRepository
from Mojing.storage.postgres_completion_event_repo import (
    PostgresCompletionEventRepository,
)
from Mojing.storage.postgres_database import PostgresDatabase
from Mojing.storage.postgres_runtime_task_repo import PostgresRuntimeTaskRepository
from Mojing.storage.postgres_tool_invocation_repo import (
    PostgresToolInvocationRepository,
)
from Mojing.storage.session_repo import SessionRepository
from Mojing.storage.session_store import SessionStore
from Mojing.storage.subagent_runtime_repo import SubagentRuntimeRepository
from Mojing.storage.subagent_store import SubagentStore
from Mojing.storage.tenant_state_repo import TenantStateRepository


@dataclass
class AppContainer:
    db: PostgresDatabase
    agent_pg_db: PostgresDatabase
    llm: VolcengineChatModel
    lite_llm: VolcengineChatModel | None
    runtime: RuntimeServices
    task_scope_locks: ScopeLockRegistry

    main_agent: MainAgent
    main_session_ingress: MainSessionIngressCoordinator | None
    sessions: SessionStore
    subagent_store: SubagentStore
    cron_scheduler: object

    skin_diary_subagent: object
    deep_report_subagent: object

    doc_repo: DocumentRepository
    obligation_repo: ObligationRepository
    session_repo: SessionRepository
    runtime_task_repo: PostgresRuntimeTaskRepository
    image_repo: ImageRepository
    hardware_ownership_repo: HardwareOwnershipRepository
    skincare_cabinet_repo: SkincareCabinetServiceClient
    skin_profile_repo: SkinProcessorProfileService
    tenant_state_repo: TenantStateRepository
    llm_cache_repo: LLMCacheRepository
    tool_invocation_repo: PostgresToolInvocationRepository
    action_usage_repo: ActionUsageRepository
    completion_event_repo: PostgresCompletionEventRepository
    subagent_runtime_repo: SubagentRuntimeRepository
    dream_repo: DreamRepository
    dream_scheduler: object
    dream_wakeup: object
    memory_ledger_repo: MemoryLedgerRepository
    delivery: DeliveryBundle
    weather_service: object | None = None
    session_guard: object | None = None
    tool_cache: object | None = None
    token_ledger: object | None = None
    redis_client: object | None = None
    mcp_hub: object | None = None
    device_mcp_hub: object | None = None

    skin_analysis_mq_submitter: object | None = None
    skin_diary_mq_submitter: object | None = None
    deep_research_mq_submitter: object | None = None
    hardware_dialogue_mq_publisher: object | None = None
    mq_publishers: list[object] = field(default_factory=list)
    mq_consumers: list[object] = field(default_factory=list)

    lifecycle: ApplicationLifecycle | None = None
    mini_llm: VolcengineChatModel | None = None

    async def start(self) -> None:
        if self.lifecycle is not None:
            await self.lifecycle.start()

    async def stop(self) -> None:
        if self.lifecycle is not None:
            await self.lifecycle.stop()
        if self.mcp_hub is not None and hasattr(self.mcp_hub, "close"):
            await self.mcp_hub.close()
        if self.device_mcp_hub is not None and hasattr(self.device_mcp_hub, "close"):
            await self.device_mcp_hub.close()
        seen_llm_ids: set[int] = set()
        extra_pool = getattr(self, "_langgraph_mini_chat_models", None)
        extra_models = list(extra_pool.values()) if isinstance(extra_pool, dict) else []
        for model_inst in (
            self.llm,
            self.lite_llm,
            self.mini_llm,
            getattr(self, "hook_llm", None),
            getattr(self, "_langgraph_mini_chat_model", None),
            *extra_models,
        ):
            if (
                model_inst is not None
                and id(model_inst) not in seen_llm_ids
                and hasattr(model_inst, "aclose")
            ):
                seen_llm_ids.add(id(model_inst))
                await model_inst.aclose()


async def build_container() -> AppContainer:
    """构建完整的应用对象依赖图，但不立即启动需要外部托管的后台资源(如监听循环/连接池)。"""
    ingress_handle: BindingHandle[MainSessionIngressCoordinator] = BindingHandle(
        "main_session_ingress"
    )
    container_handle: BindingHandle[AppContainer] = BindingHandle("app_container")

    infra = await build_infrastructure()
    agents = build_agents(infra)
    session_bundle = build_sessions(
        infra,
        agents,
        ingress_getter=ingress_handle.get,
    )
    background = build_background(
        infra,
        agents,
        session_bundle,
        ingress_provider=ingress_handle.require,
    )

    submitters = infra.messaging.submitters
    container = AppContainer(
        db=infra.db,
        agent_pg_db=infra.db,
        llm=infra.llm,
        lite_llm=infra.lite_llm,
        runtime=infra.runtime,
        task_scope_locks=infra.task_scope_locks,
        main_agent=agents.main_agent,
        main_session_ingress=None,
        sessions=session_bundle.sessions,
        subagent_store=session_bundle.subagent_store,
        cron_scheduler=background.cron_scheduler,
        skin_diary_subagent=agents.skin_diary_subagent,
        deep_report_subagent=agents.deep_report_subagent,
        doc_repo=infra.document_repo,
        obligation_repo=infra.obligation_repo,
        session_repo=infra.session_repo,
        runtime_task_repo=infra.runtime_task_repo,
        image_repo=infra.image_repo,
        hardware_ownership_repo=infra.hardware_ownership_repo,
        skincare_cabinet_repo=infra.skincare_cabinet_service,
        skin_profile_repo=infra.skin_profile_service,
        tenant_state_repo=infra.tenant_state_repo,
        llm_cache_repo=infra.llm_cache_repo,
        tool_invocation_repo=infra.tool_invocation_repo,
        action_usage_repo=infra.action_usage_repo,
        completion_event_repo=infra.completion_event_repo,
        subagent_runtime_repo=infra.subagent_runtime_repo,
        dream_repo=infra.dream_repo,
        dream_scheduler=session_bundle.dream_scheduler,
        dream_wakeup=session_bundle.dream_wakeup,
        memory_ledger_repo=infra.memory_ledger_repo,
        delivery=infra.delivery,
        weather_service=infra.weather_service,
        session_guard=infra.session_guard,
        tool_cache=infra.tool_cache,
        token_ledger=infra.token_ledger,
        redis_client=infra.redis_client,
        mcp_hub=infra.mcp_hub,
        device_mcp_hub=infra.device_mcp_hub,
        skin_analysis_mq_submitter=submitters.skin_analysis,
        skin_diary_mq_submitter=submitters.skin_diary,
        deep_research_mq_submitter=submitters.deep_research,
        hardware_dialogue_mq_publisher=submitters.hardware_dialogue,
        mq_publishers=infra.messaging.publishers,
        mq_consumers=infra.messaging.consumers,
        lifecycle=background.lifecycle,
        mini_llm=infra.mini_llm,
    )
    container_handle.bind(container)

    from Mojing.api.turn_runner import _run_turn

    async def run_context(ctx: UserTurnExecutionContext) -> None:
        await _run_turn(
            container_handle.require(),
            ctx.session_key,
            ctx.tenant_key,
            ctx.message,
            ctx.queue,
            on_text=ctx.on_text,
            on_done=ctx.on_done,
            on_error=ctx.on_error,
            on_first_token_text=ctx.on_first_token_text,
            on_first_token_status=ctx.on_first_token_status,
            media=ctx.media,
            message_id=ctx.message_id,
            device_id=ctx.device_id,
            device_code=ctx.device_code,
            prompt_surface=ctx.prompt_surface,
            capture_photo_enabled=ctx.capture_photo_enabled,
            report_id=ctx.report_id,
            origin_session_key=ctx.origin_session_key,
            ingress_id=ctx.ingress_id,
            owner_user_id=ctx.owner_user_id,
            binding_id=ctx.binding_id,
            authorized_location=ctx.authorized_location,
            on_prompt_messages=ctx.on_prompt_messages,
            on_attention_packets=ctx.on_attention_packets,
            request_link=ctx.request_link,
            on_card=ctx.on_card,
            card_id=ctx.card_id,
            option_id=ctx.option_id,
            interrupt_event=ctx.interrupt_event,
        )

    ingress = MainSessionIngressCoordinator(
        run_context,
        sessions=session_bundle.sessions,
        completion_event_repo=infra.completion_event_repo,
        dream_wakeup=session_bundle.dream_wakeup,
        activation_delivery=infra.delivery.activation_service,
    )
    container.main_session_ingress = ingress
    ingress_handle.bind(ingress)
    return container


__all__ = ["AppContainer", "build_container"]
