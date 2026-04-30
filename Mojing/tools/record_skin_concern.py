"""RecordSkinConcernTool — 生成肌肤日记当前关注确认卡片。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from simpleclaw.tools.base import Tool, ToolResult


class RecordSkinConcernTool(Tool):
    """Record a user-stated or review-confirmed skin concern.

    这个工具只用于「当前关注」承接，不代表图片检测已经确认该问题。
    """

    name = "record_skin_concern"
    description = (
        "Build a Skin Diary current concern confirmation card payload. "
        "Use when the user explicitly states a missed skin concern, when fallback needs "
        "to keep a user-claimed concern, or when the user confirms the concern. "
        "The tool does not write DB or Markdown directly; postprocess will persist it. "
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

    def __init__(self) -> None:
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
        concern = _build_concern(
            label=label,
            issue_type=issue_type,
            body_part=body_part,
            sensation=sensation,
            source=source,
            status=status,
            evidence=evidence,
            note=note,
        )

        card = _build_card([concern])
        payload = {
            "ok": True,
            "action": "current_concern_card_ready",
            "concern": concern,
            "card": card,
            "message_focus": (
                "已生成当前关注确认卡。请把 card 用自然中文发给用户确认；"
                "如果 source=user_claim，要明确这是根据用户主诉记录，"
                "不作为本次图片检测结论。不要声称已经写入数据库；"
                "后台 postprocess 会根据 postprocess_hint 沉淀到 USER.md。"
            ),
            "postprocess_hint": _build_postprocess_hint(concern),
        }
        return ToolResult(content=json.dumps(payload, ensure_ascii=False))


def _safe_enum(value: str, allowed: set[str], default: str) -> str:
    value = str(value or "").strip()
    return value if value in allowed else default


def _build_concern(
    *,
    label: str,
    issue_type: str = "",
    body_part: str = "",
    sensation: str = "",
    source: str = "user_claim",
    status: str = "pending_confirmation",
    evidence: str = "",
    note: str = "",
) -> dict[str, Any]:
    cleaned_label = _clip(label, 64) or "待确认关注"
    return {
        "label": cleaned_label,
        "issue_type": _clip(issue_type, 64),
        "body_part": _clip(body_part, 64),
        "sensation": _clip(sensation, 128),
        "source": _safe_enum(source, {"user_claim", "image_review", "mixed"}, "user_claim"),
        "status": _safe_enum(status, {"pending_confirmation", "confirmed"}, "pending_confirmation"),
        "evidence": _clip(evidence, 500),
        "note": _clip(note, 500),
        "captured_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
    }


def _clip(value: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _build_postprocess_hint(concern: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "skin_diary_current_concern",
        "target_doc": "USER.md",
        "operation": "upsert_current_concern",
        "current_concern": concern,
        "markdown_section": "skin.current_concerns",
        "instructions": (
            "将 current_concern 沉淀进 USER.md 的 skin/current concerns 区域；"
            "保留来源 user_claim/image_review/mixed；status=pending_confirmation 时保留待确认语义；"
            "source=user_claim 必须标注为用户主诉关注，不作为图片检测结论。"
        ),
    }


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
