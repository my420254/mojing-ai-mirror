"""``POST /agent/ingress`` 统一入口的请求载荷标准化与标识映射工具。"""

from __future__ import annotations

import re
from typing import Any

from loguru import logger

_IMAGE_LINE_RE = re.compile(r"^(?:\s*\[图片\]\s*)+(\S+)\s*$")
_INTERNAL_SESSION_PREFIXES = ("main:", "skin_diary:", "deep_report:")
_MAIN_SESSION_PREFIX = "main:"


def _pick(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and str(value).strip():
            return value
    return None


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _dedupe_media(media: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for ref in media:
        value = str(ref or "").strip()
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _split_image_markers(message: str, media: list[str]) -> tuple[str, list[str]]:
    """Normalize admin/debug `[图片] URL` lines into the media field."""
    text_lines: list[str] = []
    merged_media = list(media)
    for line in str(message or "").splitlines():
        match = _IMAGE_LINE_RE.match(line)
        if match:
            merged_media.append(match.group(1))
            continue
        text_lines.append(line)
    return "\n".join(text_lines).strip(), _dedupe_media(merged_media)


def normalize_session_key(raw_session: Any, tenant_key: str) -> str:
    """将路由/前端传入的会话标识归一化为内部统一会话命名空间。"""
    raw = str(raw_session or "").strip()
    if not raw:
        return f"main:{tenant_key}"
    if raw.startswith(_INTERNAL_SESSION_PREFIXES):
        return raw
    return f"main:{raw}"


def normalize_origin_session_key(
    raw_origin_session: Any, tenant_key: str, *, session_key: str = ""
) -> str:
    """提取并归一化供外部业务工具使用的主会话标识。"""
    raw = str(raw_origin_session or "").strip()
    if raw:
        if raw.startswith(_MAIN_SESSION_PREFIX):
            return raw
        if raw.startswith(_INTERNAL_SESSION_PREFIXES):
            return f"main:{tenant_key}"
        return f"main:{raw}"

    current = str(session_key or "").strip()
    if current.startswith(_MAIN_SESSION_PREFIX):
        return current
    return f"main:{tenant_key}"


def resolve_agent_ingress_context(payload: dict[str, Any]) -> dict[str, Any]:
    """标准化统一入口请求（``/agent/ingress``）。

    当前公开入口契约严格仅接受两类事件类型：
      - ``user_message``：用户对话输入
      - ``system_activation``：系统主动触发唤醒

    旧版 ``/agent/chat`` 与 ``/v1/chat/completions`` 载荷格式已废弃，不再在此兼容转换。
    """
    message_type = str(
        _pick(payload, "message_type", "messageType") or "user_message"
    ).strip()
    if message_type not in {"user_message", "system_activation"}:
        raise ValueError(f"unsupported message_type: {message_type}")

    if message_type == "system_activation":
        return _resolve_system_activation_ingress_context(payload)
    return _resolve_user_message_ingress_context(payload)


def _resolve_user_message_ingress_context(payload: dict[str, Any]) -> dict[str, Any]:
    device = _as_dict(payload.get("device"))
    delivery = _as_dict(payload.get("delivery"))

    # 将外部前端业务标识与 Agent 内部路由主键严格隔离；
    # 设备直连或本地调试场景可能不经过 Go Backend，因此允许这些外部字段为空。
    external_user_id = str(_pick(payload, "user_id", "userId") or "").strip() or None
    external_session_id = (
        str(_pick(payload, "session_id", "sessionId") or "").strip() or None
    )

    tenant_key = str(
        _pick(payload, "tenant_key", "tenantKey", "user_id", "userId") or "__default__"
    )
    session_key = normalize_session_key(
        _pick(payload, "session_key", "sessionKey", "session_id", "sessionId"),
        tenant_key,
    )
    origin_session_key = normalize_origin_session_key(
        _pick(
            payload,
            "origin_session_key",
            "originSessionKey",
            "origin_session_id",
            "originSessionId",
        ),
        tenant_key,
        session_key=session_key,
    )

    media: list[str] = []
    for key in ("media", "images"):
        value = payload.get(key)
        if not isinstance(value, list):
            continue
        for item in value:
            if isinstance(item, str) and item.strip():
                media.append(item.strip())

    message = str(_pick(payload, "message", "content", "text") or "")
    message, media = _split_image_markers(message, media)

    device_id = _pick(payload, "device_id", "deviceId") or _pick(
        device, "device_id", "deviceId"
    )
    device_code = _pick(payload, "device_code", "deviceCode") or _pick(
        device, "device_code", "deviceCode"
    )

    source = (
        str(
            payload.get("source") or ("device" if device_id or device_code else "app")
        ).strip()
        or "app"
    )
    delivery_format = str(
        _pick(delivery, "format")
        or _pick(payload, "delivery_format", "deliveryFormat")
        or ("openai_compatible" if source == "device" else "mojing")
    ).strip()
    delivery_mode = str(
        _pick(delivery, "mode")
        or _pick(payload, "delivery_mode", "deliveryMode")
        or "sse"
    ).strip()
    prompt_surface = (
        str(
            _pick(payload, "prompt_surface", "promptSurface")
            or ("device" if source == "device" else "app")
        ).strip()
        or "app"
    )

    authorized_location = _normalize_authorized_location(payload.get("location"))

    return {
        "message_type": "user_message",
        "source": source,
        "tenant_key": tenant_key,
        "session_key": session_key,
        "origin_session_key": origin_session_key,
        "external_user_id": external_user_id,
        "external_session_id": external_session_id,
        "message": message,
        "message_id": _pick(payload, "message_id", "messageId"),
        "media": _dedupe_media(media),
        "device_id": device_id,
        "device_code": device_code,
        "prompt_surface": prompt_surface,
        "capture_photo_enabled": _coerce_bool(
            _pick(payload, "capture_photo_enabled", "capturePhotoEnabled"),
            default=True,
        ),
        "report_id": str(_pick(payload, "report_id", "reportId") or "").strip() or None,
        "delivery_mode": delivery_mode,
        "delivery_format": delivery_format,
        "model": str(_pick(payload, "model") or _pick(delivery, "model") or ""),
        "metadata": payload.get("metadata")
        if isinstance(payload.get("metadata"), dict)
        else {},
        "upstream_trace_id": str(
            _pick(payload, "upstream_trace_id", "upstreamTraceId") or ""
        ).strip()
        or None,
        "forward_seq": _optional_int(
            _as_dict(payload.get("metadata")).get("forward_seq")
        ),
        "authorized_location": authorized_location,
        "decision": _decision_from_payload(payload),
    }


def _normalize_authorized_location(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    location: dict[str, Any] = {}
    for key in ("province", "city", "district"):
        text = str(value.get(key) or "").strip()
        if text:
            location[key] = text
    lat = value.get("latitude")
    lon = value.get("longitude")
    if lat is not None and lon is not None:
        try:
            lat_f = float(lat)
            lon_f = float(lon)
            if lat_f != 0.0 or lon_f != 0.0:
                location["latitude"] = lat_f
                location["longitude"] = lon_f
                coord = str(value.get("coordinate_type") or "").strip()
                if coord:
                    location["coordinate_type"] = coord
        except (TypeError, ValueError) as exc:
            logger.debug("request location float parse ignored: value={} err={}", value, exc)
    if not location:
        return None
    return location


def _resolve_system_activation_ingress_context(
    payload: dict[str, Any],
) -> dict[str, Any]:
    tenant_key = str(
        _pick(payload, "tenant_key", "tenantKey", "user_id", "userId") or "__default__"
    )
    session_key = normalize_session_key(
        _pick(payload, "session_key", "sessionKey", "session_id", "sessionId"),
        tenant_key,
    )
    activation_payload = _as_dict(payload.get("payload_json") or payload.get("payload"))
    source_type = str(
        _pick(payload, "source_type", "sourceType", "source") or "system"
    ).strip()
    task_id = str(
        _pick(payload, "task_id", "taskId", "source_id", "sourceId") or ""
    ).strip()
    activation_kind = str(
        _pick(payload, "activation_kind", "activationKind") or "system_activation"
    ).strip()

    return {
        "message_type": "system_activation",
        "source": source_type,
        "tenant_key": tenant_key,
        "session_key": session_key,
        "activation_kind": activation_kind,
        "task_id": task_id,
        "summary": str(
            payload.get("summary")
            or activation_payload.get("summary")
            or activation_kind
        ),
        "reminder_text": str(
            _pick(payload, "reminder_text", "reminderText", "message", "content")
            or _pick(activation_payload, "reminder_text", "reminderText")
            or ""
        ),
        "source_type": source_type,
        "source_id": _pick(payload, "source_id", "sourceId") or task_id or None,
        "source_session_key": _pick(payload, "source_session_key", "sourceSessionKey"),
        "business_ref_type": _pick(payload, "business_ref_type", "businessRefType"),
        "business_ref_id": _pick(payload, "business_ref_id", "businessRefId"),
        "priority": str(payload.get("priority") or "low"),
        "delivery_policy": str(
            _pick(payload, "delivery_policy", "deliveryPolicy") or "best_effort"
        ),
        "preempt_policy": str(
            _pick(payload, "preempt_policy", "preemptPolicy")
            or "drop_if_session_busy_or_user_arrives"
        ),
        "dedupe_key": _pick(payload, "dedupe_key", "dedupeKey"),
        "payload_json": activation_payload,
    }


def _optional_int(value: Any) -> int | None:
    if value is None or value is False:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _decision_from_payload(payload: dict[str, Any]) -> dict[str, str] | None:
    metadata = _as_dict(payload.get("metadata"))
    decision = _as_dict(payload.get("decision") or metadata.get("decision"))
    card_id = str(
        _pick(decision, "card_id", "cardId")
        or _pick(payload, "card_id", "cardId")
        or ""
    ).strip()
    option_id = str(
        _pick(decision, "option_id", "optionId")
        or _pick(payload, "option_id", "optionId")
        or ""
    ).strip()
    if not card_id or not option_id:
        return None
    return {"card_id": card_id, "option_id": option_id}


def _coerce_bool(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off"}:
        return False
    return default
