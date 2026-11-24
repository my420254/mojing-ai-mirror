"""通用 JSON 安全解析、序列化、状态归一化与内容哈希计算辅助工具(SSOT)。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

_WAIT_EXTERNAL_ALIASES: frozenset[str] = frozenset(
    {"wait_external_owned", "triggered", "external", "waiting_external"}
)


def parse_json_safe(raw: Any, default: Any = None) -> Any:
    """安全解析 JSON；入参为 dict/list 时直接透传，解析失败或空值时返回 ''default''。"""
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
    """安全解析 JSON 对象(''dict'')；解析失败或非对象类型时统一返回空字典。"""
    parsed = parse_json_safe(raw, default={})
    return parsed if isinstance(parsed, dict) else {}


def parse_json_list(raw: Any) -> list[Any]:
    """安全解析 JSON 数组(''list'')；解析失败或非数组类型时统一返回空列表。"""
    parsed = parse_json_safe(raw, default=[])
    return parsed if isinstance(parsed, list) else []


def extract_json_object(raw: Any) -> dict[str, Any] | None:
    """从大模型输出文本中提取首个顶层 JSON 对象(先整段解析，失败则按最外层 ''{...}'' 切片重解析)。"""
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
    """将对象序列化为 JSON 字符串；若入参为 None 则直接返回 None。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def normalize_status(value: Any, *, default: str = "") -> str:
    """统一归一化异步任务与状态机状态字段(外部等待别名 -> wait_external，noop -> succeeded)。"""
    status = str(value or "").strip().lower()
    if status in _WAIT_EXTERNAL_ALIASES:
        return "wait_external"
    if status == "noop":
        return "succeeded"
    return status or default


def source_chunk_hash(text: str) -> str:
    """计算文本或结构化分块的稳定 SHA-256 十六进制摘要，用于向量入库去重。"""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()
