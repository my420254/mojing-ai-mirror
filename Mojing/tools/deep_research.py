"""深度分析工具 — 向深度报告服务发起异步生成请求。

DeepResearchTool 是耦合工具（needs_followup=True）：
LLM 调用后等待工具返回，Agent 可在第 2 轮向用户确认「报告生成中」。

执行流程：
  1. prepare_task() 构造 durable task
  2. ToolExecutionRuntime 统一 submit_task()
  3. 立即返回 {"ok": true, "action": "triggered"}
  4. Worker 消费 deep_research stream → 发 HTTP → 写 nb_runtime_tasks

去重双层：
  1. 同 turn 内：_triggered_this_turn 内存标志，避免一次 LLM 调用里多次触发。
  2. 跨 turn 时间窗：time_window_dedupe，1800s 内按时间估算不重复派发。
"""

from __future__ import annotations

import json

from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope, make_trace_id
from simpleclaw.tools.base import Tool, ToolResult
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_types import MojingTaskType
from Mojing.runtime.tool_policies import time_window_dedupe
from Mojing.storage.document_repo import DocumentRepository
from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
from Mojing.utils.external_ids import fit_external_id

_MAX_USER_QUERY_CHARS = 4000
_DEFAULT_DEDUPE_WINDOW_S = 1800
_DEFAULT_ESTIMATED_TOTAL_MIN = 10


class DeepResearchTool(Tool):
    """Trigger a detailed skin analysis report for the user's current skin concern."""

    name = "deep_research"
    description = "Trigger a detailed skin analysis report for the user's current skin concern."
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
    }

    needs_followup = True
    execution_mode = "durable"
    tool_category = "async_task"
    durable_action = "triggered"

    def __init__(
        self,
        *,
        endpoint_url: str,
        document_repo: DocumentRepository,
        runtime_task_repo: RuntimeTaskRepository | None = None,
        dedupe_window_s: int = _DEFAULT_DEDUPE_WINDOW_S,
        estimated_total_min: int = _DEFAULT_ESTIMATED_TOTAL_MIN,
    ) -> None:
        self._endpoint_url = endpoint_url
        self._document_repo = document_repo
        self._runtime_task_repo = runtime_task_repo
        self._dedupe_window_s = max(0, int(dedupe_window_s))
        self._estimated_total_min = max(1, int(estimated_total_min))
        self._tenant_key = "__default__"
        self._session_key = "cli:direct"
        self._origin_session_key = ""
        self._query = ""
        self._triggered_this_turn = False

    def set_context(
        self,
        *,
        tenant_key: str = "",
        session_key: str = "",
        origin_session_key: str = "",
        query: str = "",
        **_,
    ) -> None:
        if tenant_key:
            self._tenant_key = tenant_key
        if session_key:
            self._session_key = session_key
        self._origin_session_key = str(origin_session_key or "").strip()
        self._query = query
        self._triggered_this_turn = False

    async def prepare_task(self, **_) -> TaskEnvelope | ToolResult:
        if self._triggered_this_turn:
            return ToolResult(content=json.dumps({"ok": True, "action": "deduped"}))

        dedupe = await self._maybe_dedupe_recent_request()
        if dedupe is not None:
            return dedupe

        # 加载用户画像
        user_profile = await self._document_repo.get(self._tenant_key, "USER.md") or ""

        parts: list[str] = []
        if self._query:
            parts.append(f"用户当前问题：{self._query}")
        if user_profile.strip():
            parts.append(f"用户画像：\n{user_profile.strip()}")
        user_query = "\n\n".join(parts)[:_MAX_USER_QUERY_CHARS].strip()

        if not self._tenant_key or not user_query:
            return ToolResult(
                content=json.dumps({"ok": False, "error": "missing user context"}, ensure_ascii=False),
                ok=False,
            )

        trace_id = make_trace_id()
        payload_user_id = fit_external_id(self._tenant_key)
        payload_session_id = fit_external_id(self._origin_session_key or self._session_key)
        payload = {
            "user_id":    payload_user_id,
            "session_id": payload_session_id,
            "user_query": user_query,
            "trace_id":   trace_id,
        }

        return TaskEnvelope(
            task_type=MojingTaskType.DEEP_RESEARCH,
            payload=payload,
            stream=MojingTaskStream.DEEP_RESEARCH,
            tenant_key=self._tenant_key,
            session_key=self._session_key,
            scope_key=f"{MojingTaskType.DEEP_RESEARCH}:{self._session_key}",
            trace_id=trace_id,
            service_role="mojing:deep-research",
        )

    async def on_task_submitted(self, task: TaskEnvelope, queue_id: str) -> None:
        self._triggered_this_turn = True
        logger.info(
            "deep_research queued: tenant={} session={} task_id={} queue_id={}",
            self._tenant_key, self._session_key, task.task_id, queue_id,
        )

    def durable_result(self, task: TaskEnvelope, queue_id: str) -> ToolResult:
        where = "小程序「我的报告」页面"
        return ToolResult(
            content=json.dumps(
                {
                    "ok": True,
                    "action": self.durable_action,
                    "estimated_minutes": self._estimated_total_min,
                    "where": where,
                    "message_focus": (
                        f"深度报告已派发，预计 {self._estimated_total_min} 分钟内生成。"
                        f"请告诉用户大概多久可以看到，以及去{where}查看。"
                        "第一轮如果已经安抚过，这一轮不要重复安抚，重点说清楚落地信息。"
                    ),
                    "task_id": task.task_id,
                    "queue_id": queue_id,
                },
                ensure_ascii=False,
            )
        )

    async def _maybe_dedupe_recent_request(self) -> ToolResult | None:
        if self._runtime_task_repo is None or not self._tenant_key:
            return None
        return await time_window_dedupe(
            runtime_task_repo=self._runtime_task_repo,
            tenant_key=self._tenant_key,
            task_type=MojingTaskType.DEEP_RESEARCH,
            dedupe_window_s=self._dedupe_window_s,
            estimated_total_min=self._estimated_total_min,
            in_progress_focus=lambda elapsed, remaining: (
                f"用户之前（约 {elapsed} 分钟前）已经触发过深度报告，"
                f"还在生成中，大概还要 {remaining} 分钟。请告诉用户耐心等等，"
                "不要重复说『我帮你触发』。"
            ),
            likely_done_focus=lambda elapsed: (
                f"用户之前（约 {elapsed} 分钟前）触发的报告按时间估算应该差不多好了。"
                "请引导用户去小程序「我的报告」页面查看；如果还没显示再等几分钟。"
            ),
        )
