"""NotifySkinDiaryChatTool — 主 Agent 向肌肤日记子 Agent 发送任务通知。

这是会回 ack 的 trigger 工具（needs_followup=True）：
主 Agent 调用此工具后会先拿到“已派发”的工具结果，再继续回复用户；
子 Agent 的真实执行发生在后台 worker 中，不阻塞主 Agent。

子 Agent 的 session_key 直接由 tenant_key 派生（"skin_diary:{tenant_key}"），
不需要查询额外的 DB 表，隔离通过 session_key 前缀实现。

触发时机（主 Agent 系统提示词应声明）：
  - 用户主动询问肌肤日记或想查看皮肤分析时
  - 图片分析完成后，provider 注入首次肌肤日记路由事实时
"""

from __future__ import annotations

import json

from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope
from simpleclaw.tools.base import Tool, ToolResult
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_types import MojingTaskType
from Mojing.runtime.tool_results import tool_submitted


class NotifySkinDiaryChatTool(Tool):
    """向肌肤日记子 Agent 发送任务消息（非阻塞，后台执行）。"""

    name = "notify_skin_diary_chat"
    description = (
        "把用户关于肌肤日记、皮肤状态、皮肤分析结果的问题转交给肌肤日记助手。"
        "调用后立即返回，不等待子 Agent 完成。用户原话会被自动转发，无需你改写。"
        "适用场景：用户想查看、解释、继续聊或刷新肌肤日记。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "intent": {
                "type": "string",
                "enum": ["chat", "handoff"],
                "description": (
                    "chat=转交肌肤日记助手基于已有日记继续回答；"
                    "handoff=主 Agent 明确派肌肤日记助手触发生成、刷新、更新或重生成。"
                ),
                "default": "chat",
            },
        },
        "required": [],
    }

    needs_followup = True  # 工具立即返回 stub，模型拿着 ack 在第 2 轮向用户说话
    execution_mode = "durable"
    tool_category = "async_task"

    def __init__(self) -> None:
        self._tenant_key = "__default__"
        self._origin_session_key = ""
        self._query = ""

    def set_context(
        self,
        *,
        tenant_key: str = "",
        session_key: str = "",
        query: str = "",
        **_,
    ) -> None:
        """由 SessionStore.set_turn_context() 在每轮开始时调用。"""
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

        # session_key 直接派生，不需要查 DB
        skin_session_key = f"skin_diary:{self._tenant_key}"
        handoff_contract: dict[str, object] = {
            "kind": "skin_diary",
            "intent": intent,
        }
        if intent == "handoff":
            handoff_contract.update({
                "required_tool": "generate_skin_diary",
                "show_existing_first": False,
                "allow_natural_reply_only_on": ["deferred", "deduped", "failed"],
                "forbid_claiming_completion_without_tool": True,
            })
        return TaskEnvelope(
            task_type=MojingTaskType.SUBAGENT_DISPATCH,
            payload={
                "session_key": skin_session_key,
                "tenant_key": self._tenant_key,
                "message": query,
                "user_query": query,
                "action_key": "skin_diary.handoff",
                "source": "notify_skin_diary_chat",
                "origin_session_key": self._origin_session_key,
                "handoff_contract": handoff_contract,
            },
            stream=MojingTaskStream.SUBAGENT_DISPATCH,
            tenant_key=self._tenant_key,
            session_key=skin_session_key,
            scope_key=f"{MojingTaskType.SUBAGENT_DISPATCH}:{skin_session_key}",
            service_role="mojing:subagent-dispatch",
        )

    async def on_task_submitted(self, task: TaskEnvelope, queue_id: str) -> None:
        logger.info(
            "notify_skin_diary_chat: queued task for tenant={} session_key={} queue_id={}",
            self._tenant_key,
            task.session_key,
            queue_id,
        )

    def durable_result(self, task: TaskEnvelope, queue_id: str) -> ToolResult:
        contract = task.payload.get("handoff_contract") if isinstance(task.payload, dict) else {}
        intent = str((contract or {}).get("intent") or "chat")
        if intent == "handoff":
            message_focus = (
                "已把生成或刷新肌肤日记的请求交给肌肤日记助手。"
                "请告诉用户后续去【肌肤日记】会话框查看生成进度或结果。"
                "不要说成主 Agent 已经完成分析，也不要复述具体肌肤结论。"
            )
        else:
            message_focus = (
                "已把这个肌肤日记相关问题交给肌肤日记助手继续看。"
                "请告诉用户去【肌肤日记】会话框继续看具体解释或护理安排。"
                "不要说成主 Agent 已经完成分析，也不要复述具体肌肤结论。"
            )
        return tool_submitted(
            tool=self.name,
            task_id=task.task_id,
            queue_id=queue_id,
            subagent="skin_diary_chat",
            where="肌肤日记会话框",
            message_focus=message_focus,
        )


def _normalize_intent(value: object) -> str:
    text = str(value or "").strip()
    if text == "handoff":
        return "handoff"
    return "chat"
