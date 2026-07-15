"""Device-specific attention providers."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from simpleclaw.context.providers import AttentionPacket, ContextBuildContext
from simpleclaw.core.messages import ToolResultMessage, UserMessage

from Mojing.storage.image_repo import normalize_image_ref


@dataclass(slots=True)
class DeviceCapturedPhotoAttentionProvider:
    """Expose one newly captured device photo as model-visible media."""

    source: str = "device_captured_photo"
    priority: int = 9
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        photo = _latest_captured_photo_after_last_user(ctx.history)
        if photo is None:
            return []

        return [AttentionPacket(
            content=[
                {
                    "type": "image_url",
                    "image_url": {"url": photo["image_url"]},
                }
            ],
            source=self.source,
            priority=self.priority,
            lifetime="until_changed",
            role="user",
            placement=self.placement,
            metadata={"subject_id": photo["subject_id"]},
        )]


def _latest_captured_photo_after_last_user(history: list[Any]) -> dict[str, str] | None:
    last_user_idx = -1
    for index, message in enumerate(history):
        if isinstance(message, UserMessage):
            last_user_idx = index

    for message in reversed(history[last_user_idx + 1:]):
        if not isinstance(message, ToolResultMessage):
            continue
        payload = _parse_object(message.content)
        if payload is None:
            continue
        if str(payload.get("action") or "").strip() != "photo_ready":
            continue
        if str(payload.get("command") or "").strip() != "capture_photo":
            continue

        image_url = normalize_image_ref(
            str(payload.get("cleanPhotoUrl") or payload.get("photoUrl") or "")
        )
        if not image_url:
            continue

        capture_request_id = str(payload.get("captureRequestId") or "").strip()
        return {
            "image_url": image_url,
            "subject_id": capture_request_id or message.call_id or image_url,
        }
    return None


def _parse_object(content: str) -> dict[str, Any] | None:
    try:
        value = json.loads(content)
    except (TypeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None
