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
from datetime import datetime, timedelta, timezone
from typing import Any

from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope
from simpleclaw.tools.base import Tool, ToolResult
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_types import MojingTaskType
from Mojing.runtime.tool_results import tool_submitted


_STALE_SELFIE_AFTER = timedelta(hours=8)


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
            "allow_stale_selfie": {
                "type": "boolean",
                "description": (
                    "仅当工具曾提示自拍已超过时效，且用户明确表示不补新自拍、同意沿用之前图片时设为 true。"
                    "默认 false；不要为了省事主动设为 true。"
                ),
                "default": False,
            },
        },
        "required": [],
    }

    needs_followup = True  # 工具立即返回 stub，模型拿着 ack 在第 2 轮向用户说话
    execution_mode = "durable"
    tool_category = "async_task"

    def __init__(self, *, runtime_task_repo: Any | None = None, image_repo: Any | None = None) -> None:
        self._runtime_task_repo = runtime_task_repo
        self._image_repo = image_repo
        self._tenant_key = "__default__"
        self._origin_session_key = ""
        self._query = ""
        self._media: list[str] = []

    def set_context(
        self,
        *,
        tenant_key: str = "",
        session_key: str = "",
        query: str = "",
        media: list[str] | None = None,
        **_,
    ) -> None:
        """由 SessionStore.set_turn_context() 在每轮开始时调用。"""
        if tenant_key:
            self._tenant_key = tenant_key
        self._origin_session_key = str(session_key or "").strip()
        self._query = str(query or "").strip()
        self._media = list(media or [])

    async def prepare_task(self, **params) -> TaskEnvelope | ToolResult:
        query = self._query or str(params.get("task") or "").strip()
        if not query:
            return ToolResult(
                content=json.dumps({"ok": False, "error": "missing user query"}, ensure_ascii=False),
                ok=False,
            )

        intent = _normalize_intent(params.get("intent"))
        if intent == "handoff":
            stale_block = await self._maybe_block_stale_selfie(
                allow_stale_selfie=bool(params.get("allow_stale_selfie")),
            )
            if stale_block is not None:
                return stale_block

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
        source = await self._current_image_analysis_source()
        payload = {
            "session_key": skin_session_key,
            "tenant_key": self._tenant_key,
            "message": query,
            "user_query": query,
            "action_key": "skin_diary.handoff",
            "source": "notify_skin_diary_chat",
            "origin_session_key": self._origin_session_key,
            "handoff_contract": handoff_contract,
        }
        if source.get("source_task_id"):
            payload["source_task_id"] = source["source_task_id"]
        if source.get("source_image_id"):
            payload["source_image_id"] = source["source_image_id"]
        if source.get("source_image_ref"):
            payload["source_image_ref"] = source["source_image_ref"]
        return TaskEnvelope(
            task_type=MojingTaskType.SUBAGENT_DISPATCH,
            payload=payload,
            stream=MojingTaskStream.SUBAGENT_DISPATCH,
            tenant_key=self._tenant_key,
            session_key=skin_session_key,
            scope_key=f"{MojingTaskType.SUBAGENT_DISPATCH}:{skin_session_key}",
            service_role="mojing:subagent-dispatch",
        )

    async def _current_image_analysis_source(self) -> dict[str, str]:
        latest_image = await self._latest_image_record()
        image_id = str((latest_image or {}).get("image_id") or "").strip()
        source: dict[str, str] = {}
        if image_id:
            source["source_image_id"] = image_id
        image_ref = str((latest_image or {}).get("image_ref") or "").strip()
        if image_ref:
            source["source_image_ref"] = image_ref
        if not image_id or self._runtime_task_repo is None:
            return source
        finder = getattr(self._runtime_task_repo, "find_latest_by_scope_key", None)
        if not callable(finder):
            return source
        try:
            task = await finder(
                tenant_key=self._tenant_key,
                task_type=MojingTaskType.IMAGE_ANALYSIS,
                scope_key=f"image_analysis:{self._tenant_key}:{image_id}",
            )
        except Exception:
            return source
        task_id = str((task or {}).get("task_id") or "").strip()
        if task_id:
            source["source_task_id"] = task_id
        return source

    async def _latest_image_record(self) -> dict[str, Any] | None:
        if self._image_repo is None:
            return None
        finder = getattr(self._image_repo, "find_latest_job", None)
        if not callable(finder):
            return None
        try:
            return await finder(self._tenant_key)
        except Exception:
            return None

    async def _maybe_block_stale_selfie(self, *, allow_stale_selfie: bool) -> ToolResult | None:
        if self._media or self._image_repo is None:
            return None
        if allow_stale_selfie:
            return None
        getter = getattr(self._image_repo, "get_latest_time", None)
        if not callable(getter):
            return None
        try:
            last_time = await getter(self._tenant_key)
        except Exception as exc:
            logger.warning("notify_skin_diary_chat stale selfie check failed: tenant={} err={}", self._tenant_key, exc)
            return None
        if last_time is None:
            return None

        now = datetime.now(timezone.utc) if last_time.tzinfo is not None else datetime.utcnow()
        delta = now - last_time if last_time.tzinfo is not None else now - last_time.replace(tzinfo=None)
        if delta < _STALE_SELFIE_AFTER:
            return None

        age = _format_age(delta)
        payload = {
            "ok": True,
            "action": "blocked",
            "reason": "stale_selfie",
            "phase": "needs_user_confirmation",
            "stale_selfie_age": age,
            "runtime_task_created": False,
            "message_focus": (
                f"用户上次自拍/肤况图是{age}。不要说肌肤日记已经提交或开始生成。"
                "请告诉用户：为了让今日肌肤日记更贴近当前状态，建议先补一张当前清晰自拍；"
                "如果现在不方便，也可以明确说沿用之前那张。"
            ),
            "model_guidance": (
                "本次 notify_skin_diary_chat 没有派发，因为当前可用自拍已超过时效。"
                "先让用户选择补新图或沿用旧图；用户明确沿用旧图后，可以再次调用 "
                "notify_skin_diary_chat(intent=\"handoff\", allow_stale_selfie=true)。"
            ),
        }
        return ToolResult(content=json.dumps(payload, ensure_ascii=False), ok=True)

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
                "请告诉用户后续去【肌肤日记】页面查看生成进度或结果。"
                "不要说成主 Agent 已经完成分析，也不要复述具体肌肤结论。"
            )
        else:
            message_focus = (
                "已把这个肌肤日记相关问题交给肌肤日记助手继续看。"
                "请告诉用户去【肌肤日记】页面继续看具体解释或护理安排。"
                "不要说成主 Agent 已经完成分析，也不要复述具体肌肤结论。"
            )
        return tool_submitted(
            tool=self.name,
            task_id=task.task_id,
            queue_id=queue_id,
            subagent="skin_diary_chat",
            where="肌肤日记页面",
            message_focus=message_focus,
        )


def _normalize_intent(value: object) -> str:
    text = str(value or "").strip()
    if text == "handoff":
        return "handoff"
    return "chat"


def _format_age(delta: timedelta) -> str:
    total_seconds = max(0, int(delta.total_seconds()))
    hours = total_seconds // 3600
    days = hours // 24
    if days > 0:
        rest_hours = hours % 24
        if rest_hours:
            return f"约{days}天{rest_hours}小时前"
        return f"约{days}天前"
    if hours > 0:
        return f"约{hours}小时前"
    minutes = max(1, total_seconds // 60)
    return f"约{minutes}分钟前"
