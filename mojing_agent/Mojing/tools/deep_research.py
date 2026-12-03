from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from loguru import logger
from pydantic import BaseModel, Field

from Mojing.delivery.cards import task_card
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_protocol import TaskEnvelope, make_trace_id
from Mojing.runtime.task_types import MojingTaskType
from Mojing.runtime.tool_runtime.policies import time_window_dedupe
from Mojing.runtime.tool_runtime.results import tool_deduped, tool_submitted
from Mojing.services.skin_profile_context import resolve_latest_skin_profile_context
from Mojing.storage.document_repo import DocumentRepository
from Mojing.storage.image_repo import ImageRepository
from Mojing.storage.postgres_runtime_task_repo import PostgresRuntimeTaskRepository as RuntimeTaskRepository
from Mojing.tools.base import InjectedToolArg, Tool, ToolResult

_MAX_USER_QUERY_CHARS = 4000
_DEFAULT_DEDUPE_WINDOW_S = 600
_DEFAULT_ESTIMATED_TOTAL_MIN = 10


class DeepResearchArgs(BaseModel):
    after_complete: Literal["none", "skin_diary"] = Field(
        default="none",
        description=(
            "Optional deterministic continuation after deep skin report succeeds. "
            "MUST stay 'none' unless the user EXPLICITLY asked to generate today's skin diary "
            "after the deep report finishes."
        ),
    )
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")
    session_key: Annotated[str, InjectedToolArg] = Field(default="")
    origin_session_key: Annotated[str, InjectedToolArg] = Field(default="")
    query: Annotated[str, InjectedToolArg] = Field(default="")
    message_id: Annotated[str | None, InjectedToolArg] = Field(default=None)
    handoff_contract: Annotated[dict[str, Any], InjectedToolArg] = Field(
        default_factory=dict
    )


EmptyArgs = DeepResearchArgs


class DeepResearchTool(Tool):

    name = "deep_research"
    description = (
        "只有用户明确要求生成、刷新或重新生成深度肌肤报告时才调用。"
        "只要用户 24 小时内发过清晰正脸照（包括前面轮次刚发的照片）或有过 24 小时内可用的皮肤分析记录，即可直接调用，无需在本条消息重复附带照片。"
        "如果超过 24 小时或从未拍过照，再引导用户先重新拍一张清晰正脸照。"
        "今天已经有一份深度报告时不要再次调用，请用户打开已有报告；"
        "只有用户明确说重新生成、再来一版或刷新时才可以再提交一次。"
        "本工具只提交生成任务，不会立刻返回完整报告。不要说报告已经生成完成。"
    )
    args_schema = DeepResearchArgs

    needs_followup = True
    should_defer = True
    execution_mode = "durable"
    tool_category = "async_task"
    durable_action = "submitted"

    def __init__(
        self,
        *,
        document_repo: DocumentRepository,
        image_repo: ImageRepository | None = None,
        runtime_task_repo: RuntimeTaskRepository | None = None,
        skin_profile_repo: Any | None = None,
        obligation_repo: Any | None = None,
        dedupe_window_s: int = _DEFAULT_DEDUPE_WINDOW_S,
        estimated_total_min: int = _DEFAULT_ESTIMATED_TOTAL_MIN,
    ) -> None:
        self._document_repo = document_repo
        self._image_repo = image_repo
        self._runtime_task_repo = runtime_task_repo
        self._skin_profile_repo = skin_profile_repo
        self._obligation_repo = obligation_repo
        self._dedupe_window_s = max(0, int(dedupe_window_s))
        self._estimated_total_min = max(1, int(estimated_total_min))
        self._submitted_turn_keys: set[str] = set()

    async def prepare_task(
        self,
        *,
        after_complete: str = "none",
        tenant_key: str = "",
        session_key: str = "",
        origin_session_key: str = "",
        query: str = "",
        message_id: str | None = None,
        handoff_contract: dict[str, Any] | None = None,
        **params: Any,
    ) -> TaskEnvelope | ToolResult:
        eff_tenant = str(tenant_key or "").strip()
        eff_session = str(session_key or "").strip()
        eff_origin = str(origin_session_key or "").strip()
        eff_message_id = str(message_id or "").strip()
        eff_contract = dict(handoff_contract or {})

        turn_dedupe_key = (
            f"{eff_tenant}:{eff_session}:{eff_message_id}"
            if (eff_tenant and eff_message_id)
            else ""
        )
        if turn_dedupe_key and turn_dedupe_key in self._submitted_turn_keys:
            return tool_deduped(
                reason="already_submitted_in_turn",
                phase="already_submitted",
                source="turn_memory",
                message_focus=(
                    "本轮已经提交过深度报告生成任务，请沿用第一次工具结果回复用户。"
                    "不要重复触发，也不要说报告已经生成完成。"
                ),
            )

        dedupe = await self._maybe_dedupe_recent_request(tenant_key=eff_tenant)
        if dedupe is not None:
            return dedupe

        user_profile = (
            await self._document_repo.get(eff_tenant, "USER.md") or ""
            if eff_tenant
            else ""
        )

        raw_query = (
            params.get("topic")
            or params.get("user_query")
            or params.get("query")
            or query
            or "请基于今日最新自拍生成面部深度护肤研究报告"
        )
        user_query = str(raw_query).strip()[:_MAX_USER_QUERY_CHARS]

        if not eff_tenant or eff_tenant == "__default__":
            return ToolResult(
                content=json.dumps(
                    {"ok": False, "error": "missing user context"}, ensure_ascii=False
                ),
                ok=False,
            )

        from Mojing.api.request_link import resolve_active_trace_id

        trace_id = resolve_active_trace_id(str(params.get("trace_id") or "").strip())
        payload_user_id = eff_tenant
        payload_session_id = await self._resolve_payload_session_id(
            tenant_key=eff_tenant,
            session_key=eff_session,
            origin_session_key=eff_origin,
        )
        lineage = _handoff_lineage_payload(eff_contract)
        skin_profile_context = await resolve_latest_skin_profile_context(
            tenant_key=eff_tenant,
            runtime_task_repo=self._runtime_task_repo,
            skin_profile_repo=self._skin_profile_repo,
            source_task_id=str(lineage.get("source_task_id") or "").strip(),
        )
        image_analysis_task_id = _first_text(
            lineage.get("source_task_id"),
            skin_profile_context.get("image_analysis_task_id"),
        )
        latest_image_ref = ""
        if self._image_repo is not None and hasattr(self._image_repo, "get_latest_job"):
            try:
                latest_img_job = await self._image_repo.get_latest_job(eff_tenant)
                if isinstance(latest_img_job, dict):
                    latest_image_ref = str(
                        latest_img_job.get("image_ref")
                        or latest_img_job.get("source_url")
                        or ""
                    ).strip()
            except Exception as exc:
                logger.warning("DeepResearchTool latest image lookup failed: {}", exc)
                latest_image_ref = ""
        turn_media = [
            str(m).strip()
            for m in (getattr(self, "_media", None) or [])
            if str(m or "").strip()
        ]
        source_image_url = _first_text(
            *(turn_media[:1]),
            skin_profile_context.get("source_image_url"),
            skin_profile_context.get("image_url"),
            lineage.get("source_image_ref"),
            latest_image_ref,
        )
        clean_after = str(after_complete or "none").strip().lower()
        if clean_after not in {"none", "skin_diary"}:
            clean_after = "none"
        payload = {
            "user_id": payload_user_id,
            "session_id": payload_session_id,
            "user_query": user_query,
            "user_md": user_profile.strip(),
            "source_image_url": source_image_url,
            "image_analysis_task_id": image_analysis_task_id,
            "trace_id": trace_id,
            "message_id": eff_message_id,
            "tenant_key": eff_tenant,
            "origin_session_key": eff_origin or payload_session_id,
            "source": "deep_report_subagent",
            "after_complete": clean_after,
        }
        payload.update(lineage)

        return TaskEnvelope(
            task_type=MojingTaskType.DEEP_RESEARCH,
            payload=payload,
            stream=MojingTaskStream.DEEP_RESEARCH,
            tenant_key=eff_tenant,
            session_key=eff_session or payload_session_id,
            scope_key=f"{MojingTaskType.DEEP_RESEARCH}:{eff_session or payload_session_id}",
            trace_id=trace_id,
            service_role="mojing:deep-research",
        )

    async def on_task_submitted(self, task: TaskEnvelope, queue_id: str) -> None:
        msg_id = str((task.payload or {}).get("message_id") or "").strip()
        if task.tenant_key and msg_id:
            if len(self._submitted_turn_keys) > 256:
                self._submitted_turn_keys.clear()
            self._submitted_turn_keys.add(
                f"{task.tenant_key}:{task.session_key}:{msg_id}"
            )
        after_complete = str((task.payload or {}).get("after_complete") or "none").strip().lower()
        if after_complete == "skin_diary" and self._obligation_repo is not None:
            origin_session = str(
                (task.payload or {}).get("origin_session_key") or task.session_key or ""
            ).strip()
            user_query = str((task.payload or {}).get("user_query") or "").strip()
            try:
                await self._obligation_repo.create_pending(
                    tenant_key=task.tenant_key,
                    session_key=origin_session or task.session_key,
                    action_type="generate_skin_diary",
                    dependency_type="deep_report_succeeded",
                    payload={
                        "source": "tool_explicit",
                        "origin_session_key": origin_session,
                        "dependency_ref_type": "runtime_task",
                        "dependency_ref_id": task.task_id,
                        "generation_input": {
                            "source": "mixed",
                            "evidence": user_query or "用户明确要求深度报告完成后生成今日肌肤日记",
                            "regeneration_reason": "user_requested_after_deep_report",
                        },
                    },
                    evidence={
                        "user_message": user_query,
                        "dependency_ref_id": task.task_id,
                        "dependency_ref_type": "runtime_task",
                    },
                    dedupe_key=f"explicit:{task.tenant_key}:{task.task_id}:generate_skin_diary",
                )
            except Exception as exc:
                logger.warning(
                    "deep_research obligation create_pending failed: tenant={} task_id={} err={}",
                    task.tenant_key,
                    task.task_id,
                    exc,
                )
        logger.info(
            "deep_research queued: tenant={} session_key={} message_id={} task_id={} queue_id={}",
            task.tenant_key,
            task.session_key,
            msg_id,
            task.task_id,
            queue_id,
        )

    def durable_result(self, task: TaskEnvelope, queue_id: str) -> ToolResult:
        is_device = str(task.session_key or "").startswith("main:") or bool(
            (task.payload or {}).get("device_id")
        )
        where = "魔镜语音同步" if is_device else "小程序「报告」页面"
        tail = "完成后我会同步告诉你。" if is_device else f"完成后可以在{where}查看完整内容。"
        return tool_submitted(
            tool=self.name,
            task_id=task.task_id,
            queue_id=queue_id,
            estimated_minutes=self._estimated_total_min,
            where=where,
            message_focus=(
                f"深度报告已经帮你提交生成啦，预计 {self._estimated_total_min} 分钟内完成，{tail}"
            ),
            card=task_card(
                card_id=f"deep_report:task:{task.task_id}",
                source_kind="deep_report",
                title="深度报告",
                body="正在生成深度报告，完成后可在这里查看。",
                task_id=task.task_id,
                status="active",
                progress_percent=0,
                retryable=True,
            ),
        )

    async def _maybe_dedupe_recent_request(
        self, *, tenant_key: str
    ) -> ToolResult | None:
        if self._runtime_task_repo is None or not tenant_key:
            return None
        return await time_window_dedupe(
            runtime_task_repo=self._runtime_task_repo,
            tenant_key=tenant_key,
            task_type=MojingTaskType.DEEP_RESEARCH,
            dedupe_window_s=self._dedupe_window_s,
            estimated_total_min=self._estimated_total_min,
            in_progress_focus=lambda elapsed, remaining: (
                f"用户之前（约 {elapsed} 分钟前）已经触发过深度报告，"
                "当前任务状态仍显示在处理中。请告诉用户还在生成中，"
                "不要说报告已经好了，也不要重复说『我帮你触发』。"
            ),
            card_for_latest=lambda latest: (
                task_card(
                    card_id=f"deep_report:task:{latest.get('task_id') or 'unknown'!s}",
                    source_kind="deep_report",
                    title="深度报告",
                    body="正在生成深度报告，完成后可在这里查看。",
                    task_id=str(latest.get("task_id") or "unknown"),
                    status="active",
                    progress_percent=int(latest.get("progress_percent") or 0),
                    retryable=True,
                )
                if str(latest.get("task_id") or "").strip()
                else None
            ),
        )

    async def _resolve_payload_session_id(
        self,
        *,
        tenant_key: str,
        session_key: str,
        origin_session_key: str,
    ) -> str:
        origin = str(origin_session_key or "").strip()
        if origin:
            if origin.startswith("main:"):
                return origin
            if ":" in origin:
                return f"main:{tenant_key}"
            return f"main:{origin}"
        sess = str(session_key or "").strip()
        if sess and not sess.startswith("deep_report:"):
            if sess.startswith("main:"):
                return sess
            if ":" in sess:
                return f"main:{tenant_key}"
            return f"main:{sess}"
        return f"main:{tenant_key}"


def _handoff_lineage_payload(contract: dict[str, Any]) -> dict[str, str]:
    if not isinstance(contract, dict):
        return {}
    out: dict[str, str] = {}
    for key in (
        "parent_handoff_task_id",
        "original_user_query",
        "origin_session_key",
        "source_task_id",
        "source_image_id",
        "source_image_ref",
    ):
        value = str(contract.get(key) or "").strip()
        if value:
            out[key] = value
    return out


def _first_text(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""
