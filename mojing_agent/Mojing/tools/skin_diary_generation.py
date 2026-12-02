from __future__ import annotations

import json
from typing import Annotated, Any

from loguru import logger
from pydantic import BaseModel, Field

from Mojing.delivery.cards import task_card
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_protocol import TaskEnvelope, make_trace_id
from Mojing.runtime.task_types import MojingTaskType
from Mojing.runtime.tool_runtime.policies import time_window_dedupe
from Mojing.runtime.tool_runtime.results import tool_submitted
from Mojing.services.skin_profile_context import resolve_latest_skin_profile_context
from Mojing.storage.document_repo import DocumentRepository
from Mojing.tools.base import InjectedToolArg, Tool, ToolResult

_DEFAULT_DEDUPE_WINDOW_S = 300


class GenerateSkinDiaryArgs(BaseModel):
    diary_date: str = Field(
        default="",
        description="Optional business date in YYYY-MM-DD when the user explicitly specifies it.",
    )
    diary_slot: str = Field(
        default="",
        description="Optional diary slot, such as morning, midday, evening, or manual.",
    )
    regeneration_reason: str = Field(
        default="",
        description="Required when refreshing an existing diary; summarize why a new version is needed.",
    )
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")
    session_key: Annotated[str, InjectedToolArg] = Field(default="")
    origin_session_key: Annotated[str, InjectedToolArg] = Field(default="")
    query: Annotated[str, InjectedToolArg] = Field(default="")
    message_id: Annotated[str | None, InjectedToolArg] = Field(default=None)
    handoff_contract: Annotated[dict[str, Any], InjectedToolArg] = Field(
        default_factory=dict
    )


class GenerateSkinDiaryTool(Tool):

    name = "generate_skin_diary"
    description = (
        "只有用户明确要生成或刷新今天的肌肤日记，并且今天已有清晰正脸自拍时才调用。"
        "没有今日自拍就不要调用，请用户先拍照。"
        "当前业务日已经有日记时，只有用户明确说刷新、重新生成或再来一版才调用，并填写 regeneration_reason。"
        "本工具只提交生成任务，不会立刻返回日记正文。不要说日记已经生成完成。"
    )
    args_schema = GenerateSkinDiaryArgs

    needs_followup = True
    should_defer = True
    execution_mode = "durable"
    durable_action = "submitted"
    tool_category = "async_task"

    def __init__(
        self,
        *,
        document_repo: DocumentRepository,
        runtime_task_repo: Any | None = None,
        skin_profile_repo: Any | None = None,
        estimated_total_min: int = 3,
        dedupe_window_s: int = _DEFAULT_DEDUPE_WINDOW_S,
    ) -> None:
        self._document_repo = document_repo
        self._runtime_task_repo = runtime_task_repo
        self._skin_profile_repo = skin_profile_repo
        self._estimated_total_min = max(1, int(estimated_total_min))
        self._dedupe_window_s = max(0, int(dedupe_window_s))

    async def prepare_task(
        self,
        *,
        tenant_key: str = "",
        session_key: str = "",
        origin_session_key: str = "",
        query: str = "",
        message_id: str | None = None,
        handoff_contract: dict[str, Any] | None = None,
        **params: Any,
    ) -> TaskEnvelope | ToolResult:
        eff_tenant = str(tenant_key or "").strip()
        if not eff_tenant or eff_tenant == "__default__":
            return ToolResult(
                content=json.dumps(
                    {"ok": False, "error": "missing tenant context"}, ensure_ascii=False
                ),
                ok=False,
            )
        eff_session = str(session_key or "").strip() or f"skin_diary:{eff_tenant}"
        eff_origin_session = str(origin_session_key or "").strip()
        eff_query = str(query or "").strip()
        eff_contract = dict(handoff_contract or {})

        if self._runtime_task_repo is not None:
            dedupe = await time_window_dedupe(
                runtime_task_repo=self._runtime_task_repo,
                tenant_key=eff_tenant,
                task_type=MojingTaskType.SKIN_DIARY_GENERATION,
                dedupe_window_s=self._dedupe_window_s,
                estimated_total_min=self._estimated_total_min,
                in_progress_focus=lambda elapsed, remaining: (
                    f"用户之前（约 {elapsed} 分钟前）已经让你生成过肌肤日记，这一份还在生成中。"
                    "请告诉用户还在生成，不要说已经好了，也不要说又帮他重新生成了一份。"
                ),
            )
            if dedupe is not None:
                return dedupe

        user_md = await self._document_repo.get(eff_tenant, "USER.md") or ""
        if not user_md.strip():
            return ToolResult(
                content=json.dumps(
                    {"ok": False, "error": "missing USER.md"}, ensure_ascii=False
                ),
                ok=False,
            )

        from Mojing.api.request_link import resolve_active_trace_id

        trace_id = resolve_active_trace_id(str(params.get("trace_id") or "").strip())
        session_id = eff_origin_session or eff_session or f"skin_diary:{eff_tenant}"
        clean_message_id = str(message_id or "").strip()
        generation_input = _generation_input(params)
        payload: dict[str, Any] = {
            "tenant_key": eff_tenant,
            "user_id": eff_tenant,
            "session_key": eff_session,
            "session_id": session_id,
            "origin_session_key": eff_origin_session,
            "message_id": clean_message_id,
            "query": eff_query,
            "user_md": user_md,
            "generation_input": generation_input,
            "source": "skin_diary_subagent",
            "action_key": "skin_diary.handoff",
        }
        if generation_input.get("diary_date"):
            payload["diary_date"] = generation_input["diary_date"]
        if generation_input.get("diary_slot"):
            payload["diary_slot"] = generation_input["diary_slot"]
        if generation_input.get("regeneration_reason"):
            payload["generation_reason"] = generation_input["regeneration_reason"]
        source_task_id = str(eff_contract.get("source_task_id") or "").strip()
        if source_task_id:
            payload["source_task_id"] = source_task_id
        skin_profile_context = await resolve_latest_skin_profile_context(
            tenant_key=eff_tenant,
            runtime_task_repo=self._runtime_task_repo,
            skin_profile_repo=self._skin_profile_repo,
            source_task_id=source_task_id,
        )
        if skin_profile_context:
            payload["skin_profile"] = skin_profile_context
            payload.setdefault("profile_id", skin_profile_context.get("profile_id"))

        return TaskEnvelope(
            task_type=MojingTaskType.SKIN_DIARY_GENERATION,
            payload=payload,
            stream=MojingTaskStream.SKIN_DIARY,
            tenant_key=eff_tenant,
            session_key=eff_session,
            scope_key=f"{MojingTaskType.SKIN_DIARY_GENERATION}:{eff_tenant}",
            trace_id=trace_id,
            service_role="mojing:skin-diary",
        )

    async def on_task_submitted(self, task: TaskEnvelope, queue_id: str) -> None:
        logger.info(
            "generate_skin_diary queued: tenant={} session_key={} task_id={} queue_id={}",
            task.tenant_key,
            task.session_key,
            task.task_id,
            queue_id,
        )

    def durable_result(self, task: TaskEnvelope, queue_id: str) -> ToolResult:
        is_device = str(task.session_key or "").startswith("main:") or bool(
            (task.payload or {}).get("device_id")
        )
        tail = "完成后我会同步告诉你。" if is_device else "完成后可以在肌肤日记页面查看。"
        return tool_submitted(
            tool=self.name,
            task_id=task.task_id,
            queue_id=queue_id,
            estimated_minutes=self._estimated_total_min,
            where="肌肤日记卡片",
            message_focus=(
                f"新版肌肤日记已提交生成，预计 {self._estimated_total_min} 分钟内完成，{tail}"
            ),
            card=task_card(
                card_id=f"skin_diary:task:{task.task_id}",
                source_kind="skin_diary",
                title="肌肤日记",
                body="正在生成肌肤日记，完成后可在这里查看。",
                task_id=task.task_id,
                status="active",
                progress_percent=0,
                retryable=True,
            ),
        )


def _generation_input(params: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for key in ("diary_date", "diary_slot", "regeneration_reason"):
        value = str(params.get(key) or "").strip()
        if value:
            result[key] = value
    return result
