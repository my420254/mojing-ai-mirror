"""用于应用运行日志与链路 Trace 预览的个人敏感信息(PII)脱敏工具模块。"""

from __future__ import annotations

import ipaddress
import json
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from Mojing.infra.json_utils import parse_json_safe

_CN_MOBILE_RE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
_CN_IDCARD_RE = re.compile(r"(?<!\d)(\d{4})\d{10}(\d{3}[\dXx])(?!\d)")
_EMAIL_RE = re.compile(
    r"([a-zA-Z0-9._%+-])[a-zA-Z0-9._%+-]*(@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})"
)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.IGNORECASE)
_COORD_PAIR_RE = re.compile(
    r"(?<!\d)(-?\d{1,3}\.\d{3,})\s*,\s*(-?\d{1,3}\.\d{3,})(?!\d)"
)
_LAT_LON_FIELD_RE = re.compile(
    r'("(?:latitude|longitude|lat|lon)"\s*:\s*)-?\d{1,3}\.\d+',
    re.IGNORECASE,
)
_CLINICAL_DIAGNOSIS_RE = re.compile(
    r"((?:临床诊断|初步诊断|出院诊断|病理诊断|诊断结论|病历号|住院号|门诊号)\s*[:：]\s*)[^\n;；。\"']+",
    re.IGNORECASE,
)
_COORD_FIELD_KEYS = frozenset({"latitude", "longitude", "lat", "lon"})
_LAB_VALUE_RE = re.compile(
    r"((?:ALT|AST|WBC|RBC|PLT|Hb|Cr|IgE|TSH|谷丙转氨酶|谷草转氨酶|肌酐|血糖|白细胞|血红蛋白)\s*[:：=]?\s*)\d+(?:\.\d+)?(?:\s*[a-zA-Z/%^0-9·]+)?",
    re.IGNORECASE,
)
_SENSITIVE_QUERY_KEYS = {
    "phone",
    "mobile",
    "id_card",
    "idcard",
    "email",
    "user_name",
    "real_name",
}


_API_KEY_RE = re.compile(r"\b(sk-[A-Za-z0-9_\-]{8,})\b")
_DSN_RE = re.compile(r"(postgres(?:ql)?://[^\s:@]+:)[^\s@]+(@[^\s]+)", re.IGNORECASE)
_STREET_ADDRESS_RE = re.compile(
    r"([\u4e00-\u9fa5]{1,12}(?:路|街|大道|巷)\s*\d+\s*号(?:\s*\d+\s*[栋座幢单元])?(?:\s*\d+\s*室)?)"
)


def redact_pii(text: str | None) -> str:
    """对手机号、身份证号、邮箱、Bearer 令牌、精确经纬度坐标及敏感临床检验文本执行脱敏掩码。"""
    raw = str(text or "")
    if not raw:
        return ""
    masked = _CN_MOBILE_RE.sub(r"\1****\2", raw)
    masked = _CN_IDCARD_RE.sub(r"\1**********\2", masked)
    masked = _EMAIL_RE.sub(r"\1***\2", masked)
    masked = _BEARER_RE.sub(r"\1***", masked)
    masked = _COORD_PAIR_RE.sub("[已脱敏坐标]", masked)
    masked = _LAT_LON_FIELD_RE.sub(r'\1"[已脱敏坐标]"', masked)
    masked = _CLINICAL_DIAGNOSIS_RE.sub(r"\1[已脱敏临床记录]", masked)
    masked = _LAB_VALUE_RE.sub(r"\1[已脱敏检验数值]", masked)
    return masked


def redact_for_observability(text: str | None) -> str:
    """可观测性专用脱敏：严脱自然人身份凭证、门牌地址、精确经纬度与密钥；100% 保留孕哺、过敏原、化验指标与业务上下文。"""
    raw = str(text or "")
    if not raw:
        return ""
    masked = _CN_MOBILE_RE.sub(r"\1****\2", raw)
    masked = _CN_IDCARD_RE.sub(r"\1**********\2", masked)
    masked = _EMAIL_RE.sub(r"\1***\2", masked)
    masked = _BEARER_RE.sub(r"\1***", masked)
    masked = _API_KEY_RE.sub("sk-***", masked)
    masked = _DSN_RE.sub(r"\1***\2", masked)
    masked = _COORD_PAIR_RE.sub("[已脱敏坐标]", masked)
    masked = _LAT_LON_FIELD_RE.sub(r'\1"[已脱敏坐标]"', masked)
    masked = _STREET_ADDRESS_RE.sub("[已脱敏门牌地址]", masked)
    return masked


def sanitize_observability_value(value: Any, *, key_name: str = "") -> Any:
    """递归对结构化 Trace/Span 载荷执行「脱身份不脱病情」清洗。"""
    if isinstance(value, dict):
        return {
            str(k): sanitize_observability_value(v, key_name=str(k))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [sanitize_observability_value(item) for item in value]
    if isinstance(value, str):
        return redact_for_observability(value)
    if (
        key_name.strip().lower() in _COORD_FIELD_KEYS
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
    ):
        return "[已脱敏坐标]"
    return value


def sanitize_outbound_text(text: str | None) -> str:
    """面向云端 LLM/VLM 出站载荷的 Fail-Closed 隐私脱敏清洗器。"""
    try:
        return redact_pii(text)
    except Exception as exc:
        raise RuntimeError(f"outbound_pii_redaction_failed: {exc}") from exc


def _sanitize_json_value(value: Any, *, key_name: str = "") -> Any:
    if isinstance(value, dict):
        return {
            str(k): _sanitize_json_value(v, key_name=str(k)) for k, v in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_json_value(item) for item in value]
    if isinstance(value, str):
        return sanitize_outbound_text(value)
    if (
        key_name.strip().lower() in _COORD_FIELD_KEYS
        and isinstance(value, (int, float))
        and not isinstance(value, bool)
    ):
        return "[已脱敏坐标]"
    return value


def sanitize_outbound_json_str(raw: str | None) -> str:
    """结构化脱敏 JSON 字符串字段与坐标键值，始终保证产出合法 JSON 结构。"""
    text = str(raw or "")
    stripped = text.strip()
    if stripped and stripped[0] in "{[":
        parsed = parse_json_safe(text, default=None)
        if isinstance(parsed, (dict, list)):
            cleaned = _sanitize_json_value(parsed)
            return json.dumps(cleaned, ensure_ascii=False)
    return sanitize_outbound_text(text)


def sanitize_outbound_image_url(url: str | None) -> str:
    """校验并净化外发图片 URL：拦截内网/回环私有地址(防 SSRF)，并掩码 URL 查询串中的鉴权与隐私参数。"""
    raw = str(url or "").strip()
    if not raw:
        return ""
    if raw.startswith("data:image/"):
        return raw
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RuntimeError("outbound_image_url_blocked: invalid_scheme_or_host")
    host = (parsed.hostname or "").strip().lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("outbound_image_url_blocked: local_host_forbidden")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise RuntimeError("outbound_image_url_blocked: private_ip_forbidden")
    except ValueError:
        pass

    if parsed.query:
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        cleaned = [
            (
                k,
                "[REDACTED]"
                if k.lower() in _SENSITIVE_QUERY_KEYS
                else sanitize_outbound_text(v),
            )
            for k, v in pairs
        ]
        return urlunparse(parsed._replace(query=urlencode(cleaned)))
    return raw
