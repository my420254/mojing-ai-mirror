"""图片分析工具 — 将图片分析任务派发为 durable task。

AnalyzeImageTool 是解耦工具（needs_followup=False）：
LLM 在自然回复用户的同时触发此工具；工具声明 durable task，
ToolExecutionRuntime 统一入队，不阻塞流式输出。

图片解析优先级：
  1. 本轮上传的图片（media 中的最后一张）
  2. 最近一次存库的图片（ImageRepository.get_latest）

去重：同一张图在 dedupe_window_s 秒内不重复投递。

build_image_analysis_envelope（模块级辅助）：
  上传路径（server.py 在 _image_repo.store 后立刻派发）和 LLM 主动调用
  共用同一份 envelope 构造逻辑，保证 payload 字段一致。
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid

from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope
from simpleclaw.tools.base import Tool, ToolResult
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_types import MojingTaskType
from Mojing.storage.image_repo import ImageRepository


def build_image_analysis_envelope(
    *,
    tenant_key: str,
    session_key: str,
    origin_session_key: str | None = None,
    image_ref: str,
    message_id: str | None = None,
    query: str = "",
    source: str = "current_turn",
) -> TaskEnvelope:
    """构造图片分析任务信封；上传路径和 LLM 主动调用共用。

    Args:
        source: "upload"（上传时框架自动派发）/ "current_turn"（LLM 用本轮上传图）
                / "latest_known"（LLM 用历史最近一张）/ "explicit"
    """
    job_id = uuid.uuid4().hex
    msg_id = message_id or job_id
    image_id = hashlib.md5(image_ref.encode()).hexdigest()
    payload_session_id = str(origin_session_key or "").strip() or session_key

    payload = {
        "job_id": job_id,
        "tenant_key": tenant_key,
        "session_key": session_key,
        "origin_session_key": payload_session_id,
        "session_id": payload_session_id,
        "message_id": msg_id,
        "image_id": image_id,
        "user_id": tenant_key,
        "query": query,
        "image": image_ref,
        "agent_state": "image_full",
        "source": source,
    }

    return TaskEnvelope(
        task_type=MojingTaskType.IMAGE_ANALYSIS,
        payload=payload,
        stream=MojingTaskStream.IMAGE_ANALYSIS,
        tenant_key=tenant_key,
        session_key=session_key,
        scope_key=f"image_analysis:{tenant_key}:{image_id}",
        service_role="mojing:image-analysis",
    )


class AnalyzeImageTool(Tool):
    """Re-trigger image analysis for the user's previously uploaded photo."""

    name = "analyze_image"
    description = "Re-trigger image analysis for the user's previously uploaded photo."
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
    }

    needs_followup = False
    execution_mode = "durable"
    durable_action = "triggered"

    def __init__(
        self,
        *,
        image_repo: ImageRepository,
        dedupe_window_s: int = 300,
    ) -> None:
        self._image_repo = image_repo
        self._dedupe_window_s = max(0, dedupe_window_s)
        # 由 set_context() 每轮更新
        self._tenant_key = "__default__"
        self._session_key = "cli:direct"
        self._origin_session_key = ""
        self._query = ""
        self._media: list[str] = []
        self._message_id: str | None = None
        self._triggered_at: float = 0.0

    def set_context(
        self,
        *,
        tenant_key: str = "",
        session_key: str = "",
        origin_session_key: str = "",
        query: str = "",
        media: list[str] | None = None,
        message_id: str | None = None,
        **_,
    ) -> None:
        """由 SessionStore.set_turn_context() 在每轮开始时调用。"""
        if tenant_key:
            self._tenant_key = tenant_key
        if session_key:
            self._session_key = session_key
        self._origin_session_key = str(origin_session_key or "").strip()
        self._query = query
        self._media = list(media or [])
        self._message_id = message_id

    async def prepare_task(self, **_) -> TaskEnvelope | ToolResult:
        # 解析图片：本轮上传 → 最近存库
        image_ref = ""
        source = "explicit"
        if self._media:
            image_ref = self._media[-1].strip()
            source = "current_turn"
        if not image_ref:
            image_ref = await self._image_repo.get_latest(self._tenant_key) or ""
            source = "latest_known"
        if not image_ref:
            logger.warning("analyze_image: no image available for tenant={}", self._tenant_key)
            return ToolResult(content=json.dumps({"ok": False, "error": "no image available"}), ok=False)

        # 去重：同一张图在窗口期内不重复投递
        now = time.time()
        if self._triggered_at and (now - self._triggered_at) < self._dedupe_window_s:
            logger.debug("analyze_image deduped for tenant={}", self._tenant_key)
            return ToolResult(content=json.dumps({"ok": True, "action": "deduped"}))

        return build_image_analysis_envelope(
            tenant_key=self._tenant_key,
            session_key=self._session_key,
            origin_session_key=self._origin_session_key,
            image_ref=image_ref,
            message_id=self._message_id,
            query=self._query,
            source=source,
        )

    async def on_task_submitted(self, task: TaskEnvelope, queue_id: str) -> None:
        self._triggered_at = time.time()
        logger.info(
            "analyze_image queued: tenant={} job_id={} queue_id={} image={}",
            self._tenant_key, task.payload.get("job_id"), queue_id, task.payload.get("image"),
        )

    def durable_result(self, task: TaskEnvelope, queue_id: str) -> ToolResult:
        """触发型工具的标准 ack。

        注：本工具 needs_followup=False，正常路径下 LLM 看不到这段（loop 直接 DoneEvent，
        不进 iter 2）。保留是为了：① 满足 durable 协议；② 调试 / 日志可见；
        ③ 未来若改成 needs_followup=True 时立即生效。
        """
        return ToolResult(
            content=json.dumps(
                {
                    "ok": True,
                    "action": "triggered",
                    "job_id": task.payload.get("job_id"),
                    "task_id": task.task_id,
                },
                ensure_ascii=False,
            )
        )
