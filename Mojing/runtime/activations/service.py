from __future__ import annotations

from typing import Awaitable, Callable

from Mojing.runtime import SystemActivationRequest


class RuntimeActivationService:
    """业务编排与聚合服务核心组件。

    高可用设计: 统一调度底层仓储、缓存与外部依赖，屏蔽底层通信细节并提供事务与状态一致性保障。
    """
    def __init__(
        self,
        *,
        enqueue_fn: Callable[..., Awaitable[str | None]],
    ) -> None:
        self._enqueue_fn = enqueue_fn

    async def enqueue(self, request: SystemActivationRequest) -> str | None:
        return await self._enqueue_fn(
            session_key=request.session_key,
            tenant_key=request.tenant_key,
            activation_kind=request.activation_kind,
            task_id=request.task_id,
            summary=request.summary,
            reminder_text=request.reminder_text,
            source_type=request.source_type,
            source_id=request.source_id,
            source_session_key=request.source_session_key,
            business_ref_type=request.business_ref_type,
            business_ref_id=request.business_ref_id,
            priority=request.priority,
            delivery_policy=request.delivery_policy,
            preempt_policy=request.preempt_policy,
            expires_at_ms=request.expires_at_ms,
            dedupe_key=request.dedupe_key,
            persist_completion_event=request.persist_completion_event,
            payload_json=request.payload_json,
        )
