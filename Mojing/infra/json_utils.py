from __future__ import annotations

import hashlib
import json
from typing import Any

_WAIT_EXTERNAL_ALIASES: frozenset[str] = frozenset(
    {"wait_external_owned", "triggered", "external", "waiting_external"}
)


def parse_json_safe(raw: Any, default: Any = None) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return default
        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError, ValueError):
            return default
    return default


def parse_json_dict(raw: Any) -> dict[str, Any]:
    parsed = parse_json_safe(raw, default={})
    return parsed if isinstance(parsed, dict) else {}


def parse_json_list(raw: Any) -> list[Any]:
    parsed = parse_json_safe(raw, default=[])
    return parsed if isinstance(parsed, list) else []


def extract_json_object(raw: Any) -> dict[str, Any] | None:
    parsed = parse_json_safe(raw, default=None)
    if isinstance(parsed, dict):
        return parsed
    if not isinstance(raw, str):
        return None
    start = raw.find("{")
    end = raw.rfind("}") + 1
    if start >= 0 and end > start:
        sliced = parse_json_safe(raw[start:end], default=None)
        if isinstance(sliced, dict):
            return sliced
    return None


def json_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def normalize_status(value: Any, *, default: str = "") -> str:
    status = str(value or "").strip().lower()
    if status in _WAIT_EXTERNAL_ALIASES:
        return "wait_external"
    if status == "noop":
        return "succeeded"
    return status or default


def source_chunk_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()
