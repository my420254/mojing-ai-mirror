from __future__ import annotations

import os
from dataclasses import dataclass, replace
from typing import Any

from loguru import logger

from Mojing.api.composition.delivery import DeliveryBundle, build_delivery
from Mojing.config import (
    make_agent_postgres_kwargs,
    make_deep_research_service_base_url,
    make_deep_research_service_timeout_s,
    make_hook_llm_config,
    make_lite_llm_config,
    make_llm_config,
    make_llm_fallback_config,
    make_mini_agent_llm_config,
    make_redis_url,
    make_skin_diary_service_base_url,
    make_skin_diary_service_timeout_s,
    make_skin_processor_service_base_url,
    make_skin_processor_service_timeout_s,
    make_skincare_cabinet_service_base_url,
    make_skincare_cabinet_service_timeout_s,
    make_task_consumer_group,
    make_task_queue,
    make_task_stream_prefix,
    make_volcengine_search_api_key,
    make_volcengine_search_url,
    make_weather_timeout_s,
)
from Mojing.llm.volcengine_chat_model import VolcengineChatModel
from Mojing.runtime.kafka.wiring import MessagingBundle, build_business_messaging
from Mojing.runtime.scope_lock import ScopeLockRegistry
from Mojing.runtime.services import RuntimeServices
from Mojing.services.deep_research import DeepResearchServiceClient
from Mojing.services.skin_diary import SkinDiaryServiceClient
from Mojing.services.skin_processor import SkinProcessorProfileService
from Mojing.services.skincare_cabinet import SkincareCabinetServiceClient
from Mojing.services.weather import VolcengineWeatherSearchService
from Mojing.storage.action_usage_repo import ActionUsageRepository
from Mojing.storage.cron_repo import CronRepository
from Mojing.storage.document_repo import DocumentRepository
from Mojing.storage.hardware_ownership_repo import HardwareOwnershipRepository
from Mojing.storage.image_repo import ImageRepository
from Mojing.storage.obligation_repo import ObligationRepository
from Mojing.storage.postgres_completion_event_repo import (
    PostgresCompletionEventRepository,
)
from Mojing.storage.postgres_database import PostgresDatabase, ensure_agent_schema
from Mojing.storage.postgres_runtime_task_repo import PostgresRuntimeTaskRepository
from Mojing.storage.postgres_tool_invocation_repo import (
    PostgresToolInvocationRepository,
)
from Mojing.storage.session_repo import SessionRepository
from Mojing.storage.tenant_state_repo import TenantStateRepository
from Mojing.tools.registry import ToolRegistry


@dataclass(slots=True)
class InfrastructureBundle:
    db: PostgresDatabase
    registry: ToolRegistry
    llm: VolcengineChatModel
    lite_llm: VolcengineChatModel
    hook_llm: VolcengineChatModel
    session_repo: SessionRepository
    document_repo: DocumentRepository
    obligation_repo: ObligationRepository
    image_repo: ImageRepository
    hardware_ownership_repo: HardwareOwnershipRepository
    skincare_cabinet_service: SkincareCabinetServiceClient
    skin_profile_service: SkinProcessorProfileService
    tenant_state_repo: TenantStateRepository
    tool_invocation_repo: PostgresToolInvocationRepository
    action_usage_repo: ActionUsageRepository
    cron_repo: CronRepository
    runtime_task_repo: PostgresRuntimeTaskRepository
    completion_event_repo: PostgresCompletionEventRepository
    weather_service: VolcengineWeatherSearchService
    skin_diary_service: SkinDiaryServiceClient
    deep_research_service: DeepResearchServiceClient
    messaging: MessagingBundle
    task_queue: Any
    task_consumer_group: str
    runtime: RuntimeServices
    task_scope_locks: ScopeLockRegistry
    delivery: DeliveryBundle
    session_guard: Any | None = None
    tool_cache: Any | None = None
    redis_client: Any | None = None
    token_ledger: Any | None = None
    mini_llm: VolcengineChatModel | None = None
    chat_mini_llm: VolcengineChatModel | None = None


async def build_infrastructure() -> InfrastructureBundle:
    from Mojing.api.request_link import (
        llm_call_headers,
        log_durable_tool,
        log_inline_tool,
    )
    from Mojing.infra.llm_obs import observe_generation
    from Mojing.runtime.telemetry import register_llm_observers, register_tool_observers

    register_tool_observers(inline_hook=log_inline_tool, durable_hook=log_durable_tool)
    register_llm_observers(
        headers_provider=llm_call_headers, generation_observer=observe_generation
    )

    db = PostgresDatabase(**make_agent_postgres_kwargs())
    await db.connect()
    await ensure_agent_schema(db)
    from Mojing.infra.daily_quota_ledger import PgTokenLedger

    token_ledger = PgTokenLedger(db)
    await token_ledger.ensure_schema()
    logger.info("PostgreSQL Agent schema 已连接并确认完毕")

    registry = ToolRegistry()
    fallback_llm = VolcengineChatModel(
        config=replace(make_llm_fallback_config(), prefix_cache_lane="agent_fallback"),
    )
    llm = VolcengineChatModel(
        config=replace(make_llm_config(), prefix_cache_lane="agent"),
        fallback_model=fallback_llm,
    )
    lite_llm = VolcengineChatModel(
        config=replace(make_lite_llm_config(), prefix_cache_lane="agent_lite"),
        fallback_model=fallback_llm,
    )
    mini_llm = VolcengineChatModel(
        config=replace(make_mini_agent_llm_config(), prefix_cache_lane="agent_mini"),
        fallback_model=lite_llm,
    )
    chat_mini_llm = VolcengineChatModel(
        config=replace(
            make_mini_agent_llm_config(),
            max_tokens=96,
            temperature=0.5,
            thinking=False,
            prefix_cache_lane="agent_chat_mini",
        ),
        fallback_model=lite_llm,
    )
    hook_llm = VolcengineChatModel(
        config=replace(make_hook_llm_config(), prefix_cache_lane="hook"),
    )

    session_repo = SessionRepository(db)
    document_repo = DocumentRepository(db)
    obligation_repo = ObligationRepository(db)
    image_repo = ImageRepository(db)
    hardware_ownership_repo = HardwareOwnershipRepository(db)
    skincare_cabinet_service = SkincareCabinetServiceClient(
        base_url=make_skincare_cabinet_service_base_url(),
        timeout_s=make_skincare_cabinet_service_timeout_s(),
        db=db,
    )
    skin_profile_service = SkinProcessorProfileService(
        db,
        base_url=make_skin_processor_service_base_url(),
        timeout_s=make_skin_processor_service_timeout_s(),
    )
    tenant_state_repo = TenantStateRepository(db)
    tool_invocation_repo = PostgresToolInvocationRepository(db)
    action_usage_repo = ActionUsageRepository(db)
    cron_repo = CronRepository(db)
    runtime_task_repo = PostgresRuntimeTaskRepository(db)
    completion_event_repo = PostgresCompletionEventRepository(db)

    weather_service = VolcengineWeatherSearchService(
        api_url=make_volcengine_search_url(),
        api_key=make_volcengine_search_api_key(),
        timeout_s=make_weather_timeout_s(),
        fallback_enabled=True,
    )
    skin_diary_service = SkinDiaryServiceClient(
        base_url=make_skin_diary_service_base_url(),
        timeout_s=make_skin_diary_service_timeout_s(),
        db=db,
    )
    deep_research_service = DeepResearchServiceClient(
        base_url=make_deep_research_service_base_url(),
        timeout_s=make_deep_research_service_timeout_s(),
        db=db,
    )

    messaging = build_business_messaging()
    task_queue = make_task_queue()
    task_consumer_group = make_task_consumer_group()
    runtime = RuntimeServices(
        task_queue=task_queue,
        task_state_store=runtime_task_repo,
        action_usage_store=action_usage_repo,
    )
    redis_url = make_redis_url()
    task_scope_locks = ScopeLockRegistry(redis_url=redis_url)
    session_guard = None
    tool_cache = None
    redis_client = None
    if redis_url:
        try:
            import redis.asyncio as aioredis

            from Mojing.infra.session_guard import SessionGuard
            from Mojing.infra.tool_cache import ToolResultCache

            redis_client = aioredis.from_url(redis_url, decode_responses=True)
            weather_service.set_redis_client(redis_client)
            document_repo.set_redis_client(redis_client)
            skincare_cabinet_service.set_redis_client(redis_client)
            tenant_state_repo._redis = redis_client
            action_usage_repo._redis = redis_client
            session_guard = SessionGuard(redis_client, scope_locks=task_scope_locks)
            tool_cache = ToolResultCache(redis_client)
            if (
                hasattr(registry, "_execution_runtime")
                and registry._execution_runtime is not None
            ):
                registry._execution_runtime._tool_cache = tool_cache
        except Exception as exc:
            logger.warning("SessionGuard / ToolResultCache init failed: {}", exc)

    registry.set_runtime_services(runtime)
    delivery = await build_delivery(session_repo=session_repo)

    async def _project_background_task_card(task_env: Any) -> None:
        from Mojing.delivery.cards import task_card
        from Mojing.runtime.activations.targeting import resolve_main_activation_session

        payload = task_env.payload if isinstance(task_env.payload, dict) else {}
        tenant_key = str(payload.get("tenant_key") or task_env.tenant_key or "").strip()
        if not tenant_key:
            return
        ttype = str(getattr(task_env, "task_type", "") or "").strip()
        if ttype == "deep_research":
            card = task_card(
                card_id=f"deep_report:task:{task_env.task_id}",
                source_kind="deep_report",
                title="深度报告",
                body="正在生成深度报告，完成后可在这里查看。",
                task_id=task_env.task_id,
                status="active",
                progress_percent=0,
                retryable=True,
            )
            content = ""
        elif ttype == "skin_diary_generation":
            card = task_card(
                card_id=f"skin_diary:task:{task_env.task_id}",
                source_kind="skin_diary",
                title="肌肤日记",
                body="正在生成肌肤日记，完成后可在这里查看。",
                task_id=task_env.task_id,
                status="active",
                progress_percent=0,
                retryable=True,
            )
            content = ""
        else:
            return
        raw_session = str(
            payload.get("origin_session_key")
            or payload.get("session_id")
            or payload.get("session_key")
            or task_env.session_key
            or ""
        ).strip()
        main_session = resolve_main_activation_session(
            tenant_key=tenant_key,
            source_session_key=raw_session,
        )
        await delivery.activation_service.project_activation_reply(
            tenant_key=tenant_key,
            internal_session_key=main_session,
            content=content,
            source_id=task_env.task_id,
            trace_id=str(getattr(task_env, "trace_id", "") or ""),
            dedupe_key=f"bg_task_card:{ttype}:{task_env.task_id}",
            card=card,
        )

    runtime.set_task_card_projector(_project_background_task_card)

    logger.info(
        "TaskQueue configured: type={} stream_prefix={} consumer_group={}",
        task_queue.__class__.__name__,
        make_task_stream_prefix(),
        task_consumer_group,
    )
    return InfrastructureBundle(
        db=db,
        registry=registry,
        llm=llm,
        lite_llm=lite_llm,
        hook_llm=hook_llm,
        session_repo=session_repo,
        document_repo=document_repo,
        obligation_repo=obligation_repo,
        image_repo=image_repo,
        hardware_ownership_repo=hardware_ownership_repo,
        skincare_cabinet_service=skincare_cabinet_service,
        skin_profile_service=skin_profile_service,
        tenant_state_repo=tenant_state_repo,
        tool_invocation_repo=tool_invocation_repo,
        action_usage_repo=action_usage_repo,
        cron_repo=cron_repo,
        runtime_task_repo=runtime_task_repo,
        completion_event_repo=completion_event_repo,
        weather_service=weather_service,
        skin_diary_service=skin_diary_service,
        deep_research_service=deep_research_service,
        messaging=messaging,
        task_queue=task_queue,
        task_consumer_group=task_consumer_group,
        runtime=runtime,
        task_scope_locks=task_scope_locks,
        delivery=delivery,
        session_guard=session_guard,
        tool_cache=tool_cache,
        redis_client=redis_client,
        token_ledger=token_ledger,
        mini_llm=mini_llm,
        chat_mini_llm=chat_mini_llm,
    )


__all__ = ["InfrastructureBundle", "build_infrastructure"]
