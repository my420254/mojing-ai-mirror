"""RecordSkinConcernTool — 记录肌肤日记当前关注并返回确认卡片载荷。"""

from __future__ import annotations

import json
from typing import Any

from loguru import logger

from simpleclaw.tools.base import Tool, ToolResult
from Mojing.storage.skin_diary_concern_repo import SkinDiaryConcernRepository


class RecordSkinConcernTool(Tool):
    """Record a user-stated or review-confirmed skin concern.

    这个工具只用于「当前关注」承接，不代表图片检测已经确认该问题。
    """

    name = "record_skin_concern"
    description = (
        "Record a Skin Diary current concern and return a confirmation card payload. "
        "Use when the user explicitly states a missed skin concern, when fallback needs "
        "to keep a user-claimed concern, or when the user confirms the concern. "
        "If source is user_claim, it must not be described as an image detection conclusion."
    )
    parameters = {
        "type": "object",
        "properties": {
            "label": {
                "type": "string",
                "description": "短标签，如 下巴闭口、脸颊泛红、太阳穴痘痘。",
            },
            "issue_type": {
                "type": "string",
                "description": "问题类型，如 痘痘、泛红、闭口、黑头、起皮、干燥、敏感。",
            },
            "body_part": {
                "type": "string",
                "description": "具体部位，如 下巴、脸颊、鼻翼、太阳穴、额头。",
            },
            "sensation": {
                "type": "string",
                "description": "用户主观感受，如 痒、刺痛、发烫、紧绷、无感觉。",
            },
            "source": {
                "type": "string",
                "enum": ["user_claim", "image_review", "mixed"],
                "description": "关注来源。未被图片确认但用户坚持存在时使用 user_claim。",
            },
            "status": {
                "type": "string",
                "enum": ["pending_confirmation", "confirmed"],
                "description": "等待用户确认或已确认。",
            },
            "evidence": {
                "type": "string",
                "description": "用户原话或复核依据摘要，简短即可。",
            },
            "note": {
                "type": "string",
                "description": "护理或观察备注，简短即可。",
            },
        },
        "required": ["label"],
    }

    needs_followup = True

    def __init__(self, concern_repo: SkinDiaryConcernRepository) -> None:
        self._concern_repo = concern_repo
        self._tenant_key = "__default__"

    def set_context(self, *, tenant_key: str = "", **_: Any) -> None:
        if tenant_key:
            self._tenant_key = tenant_key

    async def execute(
        self,
        *,
        label: str = "",
        issue_type: str = "",
        body_part: str = "",
        sensation: str = "",
        source: str = "user_claim",
        status: str = "pending_confirmation",
        evidence: str = "",
        note: str = "",
    ) -> ToolResult:
        try:
            concern = await self._concern_repo.upsert(
                self._tenant_key,
                label=label,
                issue_type=issue_type,
                body_part=body_part,
                sensation=sensation,
                source=source,
                status=status,
                evidence=evidence,
                note=note,
            )
            concerns = await self._concern_repo.list_active(self._tenant_key, limit=5)
        except Exception as exc:
            logger.warning("record_skin_concern failed tenant={} err={}", self._tenant_key, exc)
            return ToolResult(
                ok=False,
                content=json.dumps(
                    {"ok": False, "error": "current_concern_record_failed"},
                    ensure_ascii=False,
                ),
            )

        card = _build_card(concerns or [concern])
        payload = {
            "ok": True,
            "action": "current_concern_recorded",
            "concern": concern,
            "card": card,
            "message_focus": (
                "已更新当前关注。请把 card 用自然中文发给用户确认；"
                "如果 source=user_claim，要明确这是根据用户主诉记录，"
                "不作为本次图片检测结论。"
            ),
        }
        return ToolResult(content=json.dumps(payload, ensure_ascii=False))


def _build_card(concerns: list[dict[str, Any]]) -> dict[str, Any]:
    items: list[dict[str, str]] = []
    for item in concerns[:5]:
        source = str(item.get("source") or "user_claim")
        source_label = "用户主诉关注" if source == "user_claim" else "图片复核关注"
        if source == "mixed":
            source_label = "用户反馈 + 图片复核关注"
        items.append({
            "label": str(item.get("label") or "").strip(),
            "body_part": str(item.get("body_part") or "").strip(),
            "issue_type": str(item.get("issue_type") or "").strip(),
            "sensation": str(item.get("sensation") or "").strip(),
            "source": source,
            "source_label": source_label,
            "status": str(item.get("status") or "pending_confirmation"),
        })
    return {
        "type": "skin_diary_current_concern_card",
        "title": "当前关注",
        "items": items,
        "confirmation_prompt": "你先确认这版当前关注是否准确，确认后我再按它整理今日护理步骤。",
        "disclaimer": "用户主诉关注不等同于本次图片检测结论。",
    }
