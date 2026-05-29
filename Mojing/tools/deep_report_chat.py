"""DeepReportChatTool — 主 Agent 向深度报告子 Agent 派发任务。"""

from __future__ import annotations

import json

from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope
from simpleclaw.tools.base import Tool, ToolResult
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_types import MojingTaskType
from Mojing.runtime.tool_results import tool_submitted


class DeepReportChatTool(Tool):
    """向深度报告子 Agent 发送任务消息（非阻塞，后台执行）。"""

    name = "deep_report_chat"
    description = (
        "把深度分析报告相关问题转交给深度报告助手。"
        "用户明确要求生成、刷新、重新生成深度报告时，调用本工具并传 intent=handoff。"
        "用户只是询问、解读或继续聊已有深度报告时，传 intent=chat。"
        "调用后立即返回，不等待子 Agent 完成；用户原话会自动转发。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "intent": {
                "type": "string",
                "enum": ["chat", "handoff"],
                "description": (
                    "chat=转交深度报告助手基于已有报告继续解释或回答；"
                    "handoff=用户明确要求生成、刷新、重生成深度分析报告。"
                ),
                "default": "chat",
            },
        },
        "required": [],
    }

    needs_followup = True
    execution_mode = "durable"
    tool_category = "async_task"

    def __init__(self) -> None:
        self._tenant_key = "__default__"
        self._origin_session_key = ""
        self._query = ""

    def set_context(self, *, tenant_key: str = "", session_key: str = "", query: str = "", **_) -> None:
        if tenant_key:
            self._tenant_key = tenant_key
        self._origin_session_key = str(session_key or "").strip()
        self._query = str(query or "").strip()

    async def prepare_task(self, **params) -> TaskEnvelope | ToolResult:
        query = self._query or str(params.get("task") or "").strip()
        if not query:
            return ToolResult(
                content=json.dumps({"ok": False, "error": "missing user query"}, ensure_ascii=False),
                ok=False,
            )

        intent = _normalize_intent(params.get("intent"))
        session_key = f"deep_report:{self._tenant_key}"
        handoff_contract: dict[str, object] = {
            "kind": "deep_report",
            "intent": intent,
        }
        if intent == "handoff":
            handoff_contract.update({
                "required_tool": "deep_research",
                "allow_natural_reply_only_on": ["deferred", "deduped", "failed"],
                "forbid_claiming_completion_without_tool": True,
            })
        return TaskEnvelope(
            task_type=MojingTaskType.SUBAGENT_DISPATCH,
            payload={
                "session_key": session_key,
                "tenant_key": self._tenant_key,
                "message": query,
                "user_query": query,
                "action_key": "deep_report.handoff",
                "source": "deep_report_chat",
                "origin_session_key": self._origin_session_key,
                "handoff_contract": handoff_contract,
            },
            stream=MojingTaskStream.SUBAGENT_DISPATCH,
            tenant_key=self._tenant_key,
            session_key=session_key,
            scope_key=f"{MojingTaskType.SUBAGENT_DISPATCH}:{session_key}",
            service_role="mojing:subagent-dispatch",
        )

    async def on_task_submitted(self, task: TaskEnvelope, queue_id: str) -> None:
        logger.info(
            "deep_report_chat queued: tenant={} session_key={} queue_id={}",
            self._tenant_key,
            task.session_key,
            queue_id,
        )

    def durable_result(self, task: TaskEnvelope, queue_id: str) -> ToolResult:
        contract = task.payload.get("handoff_contract") if isinstance(task.payload, dict) else {}
        intent = str((contract or {}).get("intent") or "chat")
        if intent == "handoff":
            message_focus = (
                "已把生成或刷新深度分析报告的请求交给深度报告助手。"
                "请告诉用户报告正在处理，完成后去小程序「我的报告」页面查看。"
                "不要说报告已经生成完成，也不要复述具体报告结论。"
            )
        else:
            message_focus = (
                "已把这个深度报告相关问题交给深度分析报告助手。"
                "请告诉用户去深度分析报告助手会话框中继续沟通细节。"
            )
        return tool_submitted(
            tool=self.name,
            task_id=task.task_id,
            queue_id=queue_id,
            subagent="deep_report",
            where="深度分析报告会话框",
            message_focus=message_focus,
        )


def _normalize_intent(value: object) -> str:
    text = str(value or "").strip()
    if text == "handoff":
        return "handoff"
    return "chat"
