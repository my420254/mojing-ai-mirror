"""FetchLatestImageTool — 主 Agent 按需获取历史图片上下文。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from loguru import logger

from simpleclaw.tools.base import Tool, ToolResult
from Mojing.storage.image_repo import ImageRepository


class FetchLatestImageTool(Tool):
    """同步取回最近一张历史图片，供下一轮 ReAct 以多模态方式消费。"""

    name = "fetch_latest_image"
    description = (
        "获取用户最近一次可用的历史皮肤照片，供你在下一轮真正看图后回答。"
        "仅当用户明确要求你看之前照片、对比上次、判断照片中可见皮肤状态时使用。"
        "不要用于泛泛护肤知识、情绪安抚，或 USER.md 已足够回答的情况。"
        "如果本轮用户也上传了新图，本工具会优先排除本轮新图，尝试取更早一张用于对比。"
    )
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
    }

    execution_mode = "inline"
    needs_followup = True

    def __init__(self, *, image_repo: ImageRepository) -> None:
        self._image_repo = image_repo
        self._tenant_key = "__default__"
        self._session_key = "cli:direct"
        self._origin_session_key = ""
        self._query = ""
        self._media: list[str] = []
        self._message_id: str | None = None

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
        if tenant_key:
            self._tenant_key = tenant_key
        if session_key:
            self._session_key = session_key
        self._origin_session_key = str(origin_session_key or "").strip()
        self._query = str(query or "").strip()
        self._media = [str(ref).strip() for ref in (media or []) if str(ref or "").strip()]
        self._message_id = message_id

    async def execute(self, **_) -> ToolResult:
        tenant_key = str(self._tenant_key or "").strip()
        if not tenant_key or tenant_key == "__default__":
            return _json_result(
                {
                    "ok": True,
                    "action": "image_unavailable",
                    "reason": "missing_tenant",
                    "message_focus": (
                        "当前无法定位用户的历史图片。请不要声称已经看过图片，"
                        "直接正常聊天；如果用户需要看图判断，再温柔引导她重新上传。"
                    ),
                }
            )

        try:
            record = await self._image_repo.get_latest_record_excluding(
                tenant_key,
                exclude_refs=self._media,
            )
        except Exception as exc:
            logger.warning("fetch_latest_image failed: tenant={} err={}", tenant_key, exc)
            return _json_result(
                {
                    "ok": True,
                    "action": "image_unavailable",
                    "reason": "image_lookup_failed",
                    "message_focus": (
                        "历史图片查询暂时不可用。请不要声称已经看过图片，"
                        "先根据已知画像和当前对话正常回答。"
                    ),
                }
            )

        image_url = str((record or {}).get("image_ref") or "").strip()
        if not image_url:
            return _json_result(
                {
                    "ok": True,
                    "action": "image_unavailable",
                    "reason": "image_record_unavailable",
                    "message_focus": (
                        "历史图片记录在执行时不可用。请不要声称已经看过图片，"
                        "先正常聊天；如果用户需要看图判断，再温柔引导她重新上传。"
                    ),
                }
            )

        excluded_current_turn = bool(self._media)
        source = "latest_before_current_turn" if excluded_current_turn else "latest_known"
        return _json_result(
            {
                "ok": True,
                "action": "image_fetched",
                "image_url": image_url,
                "image_id": str(record.get("image_id") or ""),
                "job_id": str(record.get("job_id") or ""),
                "uploaded_at": _format_datetime(record.get("created_at")),
                "image_status": str(record.get("status") or ""),
                "source": source,
                "excluded_current_turn": excluded_current_turn,
                "message_focus": (
                    "这是一张用户之前上传的皮肤照，不是本轮新拍结论。"
                    "请基于图片回答用户当前问题；如果本轮用户也上传了新图，"
                    "你可以把这张历史图作为对比参考。不要说用户刚刚上传了这张历史图。"
                ),
            }
        )


def _json_result(payload: dict[str, Any]) -> ToolResult:
    return ToolResult(content=json.dumps(payload, ensure_ascii=False))


def _format_datetime(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value)
