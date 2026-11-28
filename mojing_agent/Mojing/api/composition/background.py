from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

from Mojing.agent.background.cron_scheduler import CronScheduler
from Mojing.api.composition.agents import AgentBundle
from Mojing.api.composition.infrastructure import InfrastructureBundle
from Mojing.api.composition.sessions import SessionBundle
from Mojing.journey.progression import JourneyProgressionService
from Mojing.memory.memory_extract import make_memory_extract_executor
from Mojing.runtime import SystemActivationRequest
from Mojing.runtime.activations import (
    RuntimeActivationService,
    build_runtime_task_failure_activation,
)
from Mojing.runtime.completions.deep_research import DeepResearchCompletionCoordinator
from Mojing.runtime.completions.image_analysis import ImageAnalysisCompletionCoordinator
from Mojing.runtime.completions.skin_diary import SkinDiaryCompletionCoordinator
from Mojing.runtime.completions.skincare_cabinet import (
    SkincareCabinetCompletionCoordinator,
)
from Mojing.runtime.executors import (
    make_cabinet_product_record_executor,
    make_cabinet_product_research_executor,
    make_deep_research_executor,
    make_image_analysis_executor,
    make_skin_diary_generation_executor,
    make_skin_profile_sync_executor,
)
from Mojing.runtime.hosting import ApplicationLifecycle, WorkerSpec, build_task_workers
from Mojing.runtime.internal_recovery import InternalTaskRecoveryService
from Mojing.runtime.kafka.wiring import attach_status_consumers
from Mojing.runtime.outbox import OUTBOX_TASK_TYPES, OutboxDispatcher, OutboxPoller
from Mojing.runtime.streams import MojingTaskStream


@dataclass(slots=True)
class BackgroundBundle:
    cron_scheduler: CronScheduler
    lifecycle: ApplicationLifecycle


def build_background(
    infra: InfrastructureBundle,
    agents: AgentBundle,
    session_bundle: SessionBundle,
    *,
    ingress_provider: Callable[[], Any],
) -> BackgroundBundle:
    async def enqueue_activation(**kwargs):
        ingress = ingress_provider()
        session_key = str(kwargs.get("session_key") or "").strip()
        tenant_key = str(kwargs.get("tenant_key") or "").strip()
        delivery_policy = str(kwargs.get("delivery_policy") or "best_effort")
        preempt_policy = str(
            kwargs.get("preempt_policy") or "drop_if_session_busy_or_user_arrives"
        )
        persist_completion_event = bool(kwargs.get("persist_completion_event", True))
        should_defer_to_provider = (
            persist_completion_event
            and delivery_policy == "best_effort"
            and preempt_policy
            in {"drop_if_session_busy", "drop_if_session_busy_or_user_arrives"}
            and await ingress.scheduler.is_busy(session_key)
        )
        if should_defer_to_provider:
            await infra.completion_event_repo.upsert_from_activation(
                SystemActivationRequest(
                    session_key=session_key,
                    tenant_key=tenant_key,
                    activation_kind=str(kwargs.get("activation_kind") or ""),
                    task_id=str(kwargs.get("task_id") or ""),
                    summary=str(kwargs.get("summary") or ""),
                    reminder_text=str(kwargs.get("reminder_text") or ""),
                    source_type=kwargs.get("source_type", "runtime_task"),
                    source_id=kwargs.get("source_id"),
                    source_session_key=kwargs.get("source_session_key"),
                    business_ref_type=kwargs.get("business_ref_type"),
                    business_ref_id=kwargs.get("business_ref_id"),
                    priority=kwargs.get("priority", "low"),
                    delivery_policy=delivery_policy,
                    preempt_policy=preempt_policy,
                    expires_at_ms=kwargs.get("expires_at_ms"),
                    dedupe_key=kwargs.get("dedupe_key"),
                    persist_completion_event=persist_completion_event,
                    payload_json=kwargs.get("payload_json") or {},
                )
            )
            logger.info(
                "activation deferred to provider: tenant={} session={} kind={} task_id={}",
                tenant_key,
                session_key,
                kwargs.get("activation_kind"),
                kwargs.get("task_id"),
            )
            return None
        return await ingress.submit_system_activation(**kwargs)

    activation_service = RuntimeActivationService(enqueue_fn=enqueue_activation)

    async def enqueue_runtime_task_failure_activation(task, error: str) -> None:
        request = build_runtime_task_failure_activation(
            tenant_key=str(
                task.tenant_key or task.payload.get("tenant_key") or ""
            ).strip(),
            source_session_key=str(
                task.session_key or task.payload.get("session_key") or ""
            ),
            task_id=str(task.task_id or ""),
            task_type=str(task.task_type or ""),
            error=error,
            business_ref_type=str(task.payload.get("business_ref_type") or "") or None,
            business_ref_id=str(
                task.payload.get("business_ref_id") or task.payload.get("job_id") or ""
            )
            or None,
        )
        if request is None:
            return
        try:
            await activation_service.enqueue(request)
        except Exception as exc:
            logger.warning(
                "runtime task failure activation enqueue failed: type={} task_id={} err={}",
                task.task_type,
                task.task_id,
                exc,
            )

    cron_scheduler = CronScheduler(
        cron_repo=infra.cron_repo,
        session_store=session_bundle.sessions,
        activation_service=activation_service,
        runtime_task_repo=infra.runtime_task_repo,
    )

    skin_profile_sync_executors = {
        "skin_profile_sync": make_skin_profile_sync_executor(
            skin_repo=infra.skin_profile_service,
            document_repo=infra.document_repo,
            image_repo=infra.image_repo,
            tenant_state_repo=infra.tenant_state_repo,
            action_usage_repo=infra.action_usage_repo,
            runtime_task_repo=infra.runtime_task_repo,
            runtime=infra.runtime,
            activation_service=activation_service,
            obligation_repo=infra.obligation_repo,
        ),
    }
    submitters = infra.messaging.submitters

    skincare_cabinet_coordinator = SkincareCabinetCompletionCoordinator(
        runtime_task_repo=infra.runtime_task_repo,
        skincare_cabinet_service=infra.skincare_cabinet_service,
        runtime=infra.runtime,
        obligation_repo=infra.obligation_repo,
        document_repo=infra.document_repo,
    )

    outbox_executors = {
        "image_analysis": make_image_analysis_executor(
            image_repo=infra.image_repo,
            mq_submitter=submitters.skin_analysis,
            skin_processor_service=infra.skin_profile_service,
            runtime=infra.runtime,
            runtime_task_repo=infra.runtime_task_repo,
            activation_service=activation_service,
        ),
        "skin_diary_generation": make_skin_diary_generation_executor(
            mq_submitter=submitters.skin_diary,
            skin_diary_service=infra.skin_diary_service,
            runtime_task_repo=infra.runtime_task_repo,
            activation_service=activation_service,
        ),
        "cabinet_product_research": make_cabinet_product_research_executor(
            mq_submitter=submitters.skincare_cabinet,
            skincare_cabinet_service=infra.skincare_cabinet_service,
            runtime_task_repo=infra.runtime_task_repo,
            completion_coordinator=skincare_cabinet_coordinator,
        ),
        "deep_research": make_deep_research_executor(
            submitter=submitters.deep_research,
            deep_research_service=infra.deep_research_service,
            runtime_task_repo=infra.runtime_task_repo,
            activation_service=activation_service,
            obligation_repo=infra.obligation_repo,
            runtime=infra.runtime,
            document_repo=infra.document_repo,
            skin_profile_repo=infra.skin_profile_service,
        ),
    }
    outbox_dispatcher = OutboxDispatcher(
        repo=infra.runtime_task_repo,
        executors=outbox_executors,
        activation_service=activation_service,
        dlq_publisher=infra.messaging.publishers[0]
        if infra.messaging.publishers
        else None,
    )
    infra.runtime.set_outbox_handler(
        task_types=OUTBOX_TASK_TYPES,
        fast_path=outbox_dispatcher.dispatch_fast_path,
    )
    outbox_poller = OutboxPoller(outbox_dispatcher)

    worker_specs = [
        WorkerSpec(
            "worker-skin-profile-sync",
            MojingTaskStream.SKIN_PROFILE_SYNC,
            skin_profile_sync_executors,
        ),
        WorkerSpec(
            "worker-memory-extract",
            MojingTaskStream.MEMORY_EXTRACT,
            {
                "memory_extract": make_memory_extract_executor(
                    llm=infra.hook_llm,
                    db=infra.db,
                    runtime_task_repo=infra.runtime_task_repo,
                    document_repo=infra.document_repo,
                    skin_profile_repo=infra.skin_profile_service,
                ),
            },
        ),
        WorkerSpec(
            "worker-cabinet-product",
            MojingTaskStream.CABINET_PRODUCT,
            {
                "cabinet_product_record": make_cabinet_product_record_executor(
                    cabinet_repo=infra.skincare_cabinet_service,
                ),
            },
        ),
    ]
    worker_bundle = build_task_workers(
        worker_specs,
        task_queue=infra.task_queue,
        consumer_group=infra.task_consumer_group,
        task_state_store=infra.runtime_task_repo,
        scope_locks=infra.task_scope_locks,
        action_usage_store=infra.action_usage_repo,
        final_failure_handler=enqueue_runtime_task_failure_activation,
    )

    journey_progression = JourneyProgressionService(
        tenant_state_repo=infra.tenant_state_repo,
        sessions=session_bundle.sessions,
    )
    attach_status_consumers(
        infra.messaging,
        runtime_task_repo=infra.runtime_task_repo,
        image_analysis_handler=ImageAnalysisCompletionCoordinator(
            runtime_task_repo=infra.runtime_task_repo,
            image_repo=infra.image_repo,
            skin_profile_repo=infra.skin_profile_service,
            runtime=infra.runtime,
        ),
        skin_diary_handler=SkinDiaryCompletionCoordinator(
            runtime_task_repo=infra.runtime_task_repo,
            activation_service=activation_service,
            journey_progression=journey_progression,
        ),
        deep_research_handler=DeepResearchCompletionCoordinator(
            runtime_task_repo=infra.runtime_task_repo,
            activation_service=activation_service,
            deep_research_service=infra.deep_research_service,
            obligation_repo=infra.obligation_repo,
            runtime=infra.runtime,
            document_repo=infra.document_repo,
            skin_profile_repo=infra.skin_profile_service,
        ),
        skincare_cabinet_handler=skincare_cabinet_coordinator,
    )
    internal_recovery = InternalTaskRecoveryService(
        repo=infra.runtime_task_repo,
        task_queue=infra.task_queue,
    )
    lifecycle = ApplicationLifecycle(
        db=infra.db,
        workers=worker_bundle,
        cron_scheduler=cron_scheduler,
        mq_publishers=infra.messaging.publishers,
        mq_consumers=infra.messaging.consumers,
        managed_services=[
            infra.delivery.activation_service,
            outbox_poller,
            internal_recovery,
        ],
    )
    return BackgroundBundle(cron_scheduler=cron_scheduler, lifecycle=lifecycle)


__all__ = ["BackgroundBundle", "build_background"]
