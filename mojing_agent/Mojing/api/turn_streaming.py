from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from loguru import logger

from Mojing.delivery.cards import normalize_card


def _extract_card(result: Any) -> dict[str, Any] | None:
    if not isinstance(result, str):
        return None
    try:
        payload = json.loads(result)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("card"), dict):
        return None
    try:
        return normalize_card(payload["card"], required=True)
    except ValueError as exc:
        logger.warning("ignoring invalid tool result card: {}", exc)
        return None


def format_user_facing_error(raw_error: str) -> str:
    if any(
        kw in raw_error
        for kw in (
            "InvalidParameter",
            "Error while downloading",
            "dial tcp",
            "dimensions are too small",
        )
    ):
        return "抱歉，您上传的图片无法解析或尺寸过小，请尝试重新上传清晰的面部照片~"
    if any(kw in raw_error for kw in ("BadRequestError", "400")):
        return "抱歉，当前对话服务遇到了问题，请稍后重试~"
    return raw_error


async def _publish_hardware_dialogue_changed(c: Any, **fields: str) -> None:
    publisher = getattr(c, "hardware_dialogue_mq_publisher", None)
    if publisher is None:
        return
    from Mojing.api.request_link import resolve_active_trace_id

    eff_trace_id = resolve_active_trace_id(fields.pop("trace_id", None))
    try:
        await asyncio.to_thread(
            publisher.publish_changed,
            **fields,
            trace_id=eff_trace_id,
        )
    except Exception as exc:
        logger.warning(
            "hardware dialogue Kafka notification failed: user={} session={} err={}",
            fields.get("user_id", ""),
            fields.get("session_id", ""),
            exc,
        )


class _HardwareChunkBatcher:

    def __init__(
        self,
        publisher: Any,
        *,
        user_id: str,
        session_id: str,
        user_text: str = "",
        device_id: str = "",
        message_id: str = "",
        ingress_id: str = "",
        owner_user_id: str = "",
        binding_id: str = "",
        interval_s: float = 0.08,
        max_chars: int = 60,
    ) -> None:
        from Mojing.api.request_link import resolve_active_trace_id

        self._publisher = publisher
        self._fields = {
            "user_id": user_id,
            "session_id": session_id,
            "device_id": device_id,
            "message_id": message_id,
            "ingress_id": ingress_id,
            "trace_id": resolve_active_trace_id(),
            "owner_user_id": owner_user_id,
            "binding_id": binding_id,
        }
        self._user_text = str(user_text or "")
        self._buf: list[str] = []
        self._last_flush = time.monotonic()
        self._interval_s = interval_s
        self._max_chars = max_chars
        self._seq = 0
        self._started = False

    def feed(self, token: str) -> None:
        if not token:
            return
        self._buf.append(token)
        joined_len = sum(len(t) for t in self._buf)
        now = time.monotonic()
        if (
            joined_len >= self._max_chars
            or (now - self._last_flush) >= self._interval_s
        ):
            self.flush(final=False)

    def abort(self) -> None:
        self._buf = []
        self.flush(final=True, persisted=False)

    def flush(self, *, final: bool, persisted: bool | None = None) -> None:
        text = "".join(self._buf)
        self._buf = []
        self._last_flush = time.monotonic()
        if not text and not final:
            return
        self._seq += 1
        fields = {
            **self._fields,
            "text": text,
            "final": final,
            "seq": self._seq,
        }
        if persisted is not None:
            fields["persisted"] = bool(persisted)
        if not self._started:
            fields["user_text"] = self._user_text
            self._started = True
        try:
            self._publisher.publish_chunk(**fields)
        except Exception as exc:
            logger.warning(
                "hardware dialogue chunk publish failed: session={} err={}",
                self._fields.get("session_id", ""),
                exc,
            )
