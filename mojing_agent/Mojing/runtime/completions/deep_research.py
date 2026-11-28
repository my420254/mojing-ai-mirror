from __future__ import annotations

from typing import Any

from loguru import logger

from Mojing.runtime.activations import (
    RuntimeActivationService,
    build_deep_report_completion_activation,
    build_runtime_task_failure_activation,
)
from Mojing.runtime.task_types import MojingTaskType
from Mojing.services.deep_research import (
    DeepResearchServiceClient,
    ReportQueryError,
    compact_deep_research_content,
)


class DeepResearchCompletionCoordinator:

    def __init__(
        self,
        *,
        runtime_task_repo: Any,
        activation_service: RuntimeActivationService | None = None,
        deep_research_service: DeepResearchServiceClient | None = None,
        obligation_repo: Any | None = None,
        runtime: Any | None = None,
        document_repo: Any | None = None,
        skin_profile_repo: Any | None = None,
    ) -> None:
        self.runtime_task_repo = runtime_task_repo
        self.activation_service = activation_service
        self.deep_research_service = deep_research_service
        self.obligation_repo = obligation_repo
        self.runtime = runtime
        self.document_repo = document_repo
        self.skin_profile_repo = skin_profile_repo

    async def handle_completed(
        self,
        *,
        envelope: dict[str, Any],
        payload: dict[str, Any],
        output_patch: dict[str, Any],
    ) -> Any:
        task_id = _text(payload.get("task_id") or envelope.get("task_id"))
        result_id = _text(payload.get("business_ref_id") or payload.get("content_id"))
        result_ref_type = (
            _text(payload.get("business_ref_type")) or "deep_report_result"
        )
        result_summary = (
            _text(payload.get("result_summary") or payload.get("message"))
            or "deep research completed"
        )
        try:
            service_content = await self._fetch_service_content(
                envelope=envelope, payload=payload, task_id=task_id
            )
        except ReportQueryError:
            updated = await self.runtime_task_repo.mark_failed(
                task_id,
                "report_query_failed",
                summary="深度报告查询失败。不要说还没有报告，也不要开始生成新报告，请让用户稍后再试。",
                output_patch=output_patch,
            )
            await self._enqueue_failure_activation(
                envelope=envelope,
                payload=payload,
                task=updated,
                error="report_query_failed",
            )
            return updated
        compact_content = compact_deep_research_content(service_content)
        if compact_content:
            output_patch = dict(output_patch)
            deep_output = dict(output_patch.get("deepResearch") or {})
            deep_output["serviceContent"] = compact_content
            output_patch["deepResearch"] = deep_output
            result_id = result_id or _text(compact_content.get("content_id"))
            result_summary = result_summary or _text(compact_content.get("summary"))

        updated = await self.runtime_task_repo.mark_succeeded(
            task_id,
            summary=result_summary,
            business_ref_type=result_ref_type,
            business_ref_id=result_id or None,
            output_json=output_patch,
        )
        db = getattr(self.runtime_task_repo, "_db", None)
        if (
            db is not None
            and hasattr(db, "acquire")
            and isinstance(service_content, dict)
        ):
            try:
                from Mojing.rag.external_report_ingestor import (
                    format_deep_report_markdown,
                    ingest_external_report_to_personal_rag,
                )
                from Mojing.rag.personal_rag_store import PersonalRagStore

                tenant_key = _text(
                    payload.get("tenant_key")
                    or envelope.get("user_id")
                    or getattr(updated, "tenant_key", "")
                )
                rep_id = result_id or task_id
                created_at = _text(
                    service_content.get("created_at") or payload.get("completed_at")
                )
                md_text, md_meta = format_deep_report_markdown(
                    report_id=rep_id,
                    user_id=tenant_key,
                    created_at=created_at,
                    report_payload=service_content,
                )
                await ingest_external_report_to_personal_rag(
                    PersonalRagStore(db),
                    tenant_key=tenant_key,
                    report_kind="deep_report",
                    report_id=rep_id,
                    doc_name=f"面部深度护肤研究报告_{created_at[:10] or 'latest'}_{rep_id}.md",
                    markdown=md_text,
                    metadata=md_meta,
                    recorded_at=created_at or None,
                )
            except Exception as exc:
                logger.warning(
                    "deep_research completion auto-ingest to PersonalRagStore failed: {}",
                    exc,
                )
        tenant_key_resolved = _tenant_key(
            envelope=envelope, payload=payload, task=updated
        )
        rep_id_resolved = result_id or task_id
        await self.notify_completion(
            tenant_key=tenant_key_resolved,
            source_session_key=_source_session_key(
                envelope=envelope,
                payload=payload,
                task=updated,
                tenant_key=tenant_key_resolved,
            ),
            report_id=rep_id_resolved or result_id,
            task_id=task_id,
            result_ref_type=result_ref_type,
        )
        return updated

    async def notify_completion(
        self,
        *,
        tenant_key: str,
        source_session_key: str,
        report_id: str,
        task_id: str,
        result_ref_type: str = "deep_report_result",
        source_task_id: str = "",
    ) -> None:
        if self.obligation_repo is not None and self.runtime is not None and tenant_key:
            try:
                from Mojing.runtime.obligations import (
                    DEPENDENCY_DEEP_REPORT_SUCCEEDED,
                    dispatch_obligations_for_dependency,
                )
                from Mojing.services.skin_profile_context import (
                    resolve_latest_skin_profile_context,
                )

                skin_ctx = await resolve_latest_skin_profile_context(
                    tenant_key=tenant_key,
                    runtime_task_repo=self.runtime_task_repo,
                    skin_profile_repo=self.skin_profile_repo,
                    source_task_id=source_task_id,
                )
                await dispatch_obligations_for_dependency(
                    obligation_repo=self.obligation_repo,
                    runtime=self.runtime,
                    tenant_key=tenant_key,
                    dependency_type=DEPENDENCY_DEEP_REPORT_SUCCEEDED,
                    source_session_key=source_session_key,
                    profile_id=skin_ctx.get("profile_id"),
                    source_task_id=task_id,
                    dependency_business_ref_type=result_ref_type,
                    dependency_business_ref_id=report_id,
                    document_repo=self.document_repo,
                    skin_profile_context=skin_ctx,
                )
            except Exception as exc:
                logger.warning(
                    "deep_research completion obligation dispatch failed: {}", exc
                )
        if self.activation_service is not None and tenant_key and task_id and source_session_key:
            request = build_deep_report_completion_activation(
                tenant_key=tenant_key,
                source_session_key=source_session_key,
                report_id=report_id,
                task_id=task_id,
            )
            if request is not None:
                try:
                    await self.activation_service.enqueue(request)
                except Exception as exc:
                    logger.warning(
                        "deep_research completion activation enqueue failed: task_id={} err={}",
                        task_id,
                        exc,
                    )

    async def handle_failed(
        self,
        *,
        envelope: dict[str, Any],
        payload: dict[str, Any],
        error: str,
        output_patch: dict[str, Any],
    ) -> Any:
        task_id = _text(payload.get("task_id") or envelope.get("task_id"))
        updated = await self.runtime_task_repo.mark_failed(
            task_id,
            error,
            summary=_text(payload.get("message")) or "deep research failed",
            output_patch=output_patch,
        )
        await self._enqueue_failure_activation(
            envelope=envelope, payload=payload, task=updated, error=error
        )
        return updated

    async def handle_cancelled(
        self,
        *,
        envelope: dict[str, Any],
        payload: dict[str, Any],
        output_patch: dict[str, Any],
    ) -> Any:
        task_id = _text(payload.get("task_id") or envelope.get("task_id"))
        reason = _text(payload.get("cancel_reason")) or "deep research cancelled"
        updated = await self.runtime_task_repo.mark_cancelled(
            task_id,
            summary=reason,
            output_patch=output_patch,
        )
        await self._enqueue_failure_activation(
            envelope=envelope, payload=payload, task=updated, error=reason
        )
        return updated

    async def _fetch_service_content(
        self,
        *,
        envelope: dict[str, Any],
        payload: dict[str, Any],
        task_id: str,
    ) -> dict[str, Any] | None:
        if self.deep_research_service is None or not self.deep_research_service.enabled:
            return None
        user_id = _text(
            payload.get("user_id")
            or payload.get("tenant_key")
            or envelope.get("user_id")
        )
        session_id = _text(
            payload.get("session_id")
            or payload.get("source_session_id")
            or payload.get("origin_session_key")
            or envelope.get("session_id")
        )
        message_id = _text(
            payload.get("message_id")
            or payload.get("source_message_id")
            or envelope.get("message_id")
            or envelope.get("source_message_id")
        )
        if not task_id or not user_id or not session_id or not message_id:
            return None
        try:
            return await self.deep_research_service.get_service_content(
                task_id=task_id,
                user_id=user_id,
                session_id=session_id,
                message_id=message_id,
            )
        except ReportQueryError:
            raise
        except Exception as exc:
            logger.warning(
                "deep_research service content lookup failed: task_id={} err={}",
                task_id,
                exc,
            )
            return None

    async def _enqueue_completion_activation(
        self,
        *,
        envelope: dict[str, Any],
        payload: dict[str, Any],
        task: Any,
        report_id: str,
    ) -> None:
        if self.activation_service is None:
            return
        tenant_key = _tenant_key(envelope=envelope, payload=payload, task=task)
        task_id = _text(
            payload.get("task_id") or envelope.get("task_id") or _field(task, "task_id")
        )
        if not tenant_key or not task_id:
            return
        request = build_deep_report_completion_activation(
            tenant_key=tenant_key,
            source_session_key=_source_session_key(
                envelope=envelope, payload=payload, task=task, tenant_key=tenant_key
            ),
            task_id=task_id,
            report_id=report_id,
        )
        if request is None:
            return
        try:
            await self.activation_service.enqueue(request)
        except Exception as exc:
            logger.warning(
                "deep_research completion activation enqueue failed: tenant={} task_id={} err={}",
                tenant_key,
                task_id,
                exc,
            )

    async def _enqueue_failure_activation(
        self,
        *,
        envelope: dict[str, Any],
        payload: dict[str, Any],
        task: Any,
        error: str,
    ) -> None:
        if self.activation_service is None:
            return
        tenant_key = _tenant_key(envelope=envelope, payload=payload, task=task)
        task_id = _text(
            payload.get("task_id") or envelope.get("task_id") or _field(task, "task_id")
        )
        if not tenant_key or not task_id:
            return
        request = build_runtime_task_failure_activation(
            tenant_key=tenant_key,
            source_session_key=_source_session_key(
                envelope=envelope, payload=payload, task=task, tenant_key=tenant_key
            ),
            task_id=task_id,
            task_type=MojingTaskType.DEEP_RESEARCH,
            error=error,
        )
        if request is None:
            return
        try:
            await self.activation_service.enqueue(request)
        except Exception as exc:
            logger.warning(
                "deep_research failure activation enqueue failed: tenant={} task_id={} err={}",
                tenant_key,
                task_id,
                exc,
            )


def _tenant_key(*, envelope: dict[str, Any], payload: dict[str, Any], task: Any) -> str:
    return _text(
        payload.get("tenant_key")
        or payload.get("user_id")
        or envelope.get("user_id")
        or _field(task, "tenant_key")
    )


def _source_session_key(
    *,
    envelope: dict[str, Any],
    payload: dict[str, Any],
    task: Any,
    tenant_key: str,
) -> str:
    return (
        _text(
            payload.get("origin_session_key")
            or payload.get("source_session_id")
            or payload.get("session_id")
            or envelope.get("session_id")
            or _field(task, "session_key")
        )
        or f"deep_report:{tenant_key}"
    )


def _field(row: Any, key: str) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    return getattr(row, key, None)


def _text(value: Any) -> str:
    return str(value or "").strip()
