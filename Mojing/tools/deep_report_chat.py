"""DeepReportChatTool — 主 Agent 向深度报告子 Agent 派发任务。"""

from __future__ import annotations

import json

from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope
from simpleclaw.tools.base import Tool, ToolResult
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_types import MojingTaskType


class DeepReportChatTool(Tool):
    """向深度报告子 Agent 发送任务消息（非阻塞，后台执行）。"""

    name = "deep_report_chat"
    description = (
        "把用户关于深度分析报告、报告解读、深层皮肤成因的问题转交给深度报告助手。"
        "调用后立即返回，不等待子 Agent 完成。用户原话会被自动转发，无需你改写。"
        "适用场景：主 Agent 无法仅靠日常画像和通用护肤知识很好回答，"
        "需要用户进入深度分析报告会话继续聊。"
    )
    parameters = {
        "type": "object",
        "properties": {},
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

        message = (
            f"{query}\n\n"
            "【任务要求】\n"
            "主 Agent 已将本轮判断为深度分析报告生成任务。"
            "请优先调用 deep_research 工具；如果工具返回 deferred/deduped/failed，"
            "再根据工具反馈自然回复用户。"
        )
        session_key = f"deep_report:{self._tenant_key}"
        return TaskEnvelope(
            task_type=MojingTaskType.SUBAGENT_DISPATCH,
            payload={
                "session_key": session_key,
                "tenant_key": self._tenant_key,
                "message": message,
                "source": "deep_report_chat",
                "origin_session_key": self._origin_session_key,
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
        return ToolResult(
            content=json.dumps(
                {
                    "ok": True,
                    "action": "queued",
                    "subagent": "deep_report",
                    "where": "深度分析报告会话框",
                    "message_focus": (
                        "已把这个问题交给深度分析报告助手。"
                        "请告诉用户去深度分析报告助手会话框中继续沟通细节。"
                    ),
                    "task_id": task.task_id,
                    "queue_id": queue_id,
                },
                ensure_ascii=False,
            )
        )
