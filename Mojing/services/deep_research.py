"""HTTP client for the external DeepResearch service."""

from __future__ import annotations

import json
from typing import Any

from loguru import logger


class DeepResearchServiceClient:
    """Read DeepResearch-owned selected content through its public API."""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_s: float = 5.0,
        transport: Any | None = None,
    ) -> None:
        self._base_url = str(base_url or "").strip().rstrip("/")
        self._timeout_s = max(1.0, float(timeout_s or 5.0))
        self._transport = transport
        self._local_reports: dict[str, dict[str, Any]] = {}

    def register_local_report(self, report_id: str, report: dict[str, Any]) -> None:
        self._local_reports[str(report_id)] = report
        task_id = str(report.get("task_id") or "").strip()
        if task_id:
            self._local_reports[task_id] = report

    @property
    def enabled(self) -> bool:
        return bool(self._base_url)

    async def get_service_content(
        self,
        *,
        task_id: str,
        user_id: str,
        session_id: str,
        message_id: str,
    ) -> dict[str, Any] | None:
        def _fallback_local() -> dict[str, Any] | None:
            local = self._local_reports.get(task_id) or (
                next(reversed(list(self._local_reports.values())), None) if self._local_reports else None
            )
            if local:
                return {
                    "report_id": local.get("report_id") or task_id,
                    "content_id": local.get("report_id") or task_id,
                    "status": "completed",
                    "title": local.get("title") or "深度护肤分析报告",
                    "summary": local.get("summary") or "深度分析报告已生成",
                    "content": local,
                    "data": {
                        "content_markdown": local.get("content_markdown") or "",
                    },
                }
            return None

        if not self.enabled:
            return _fallback_local()
        params = {
            "task_id": _required_text(task_id, "task_id"),
            "user_id": _required_text(user_id, "user_id"),
            "session_id": _required_text(session_id, "session_id"),
            "message_id": _required_text(message_id, "message_id"),
        }
        try:
            import httpx
        except ImportError:
            logger.warning("DeepResearch service query skipped: httpx is required")
            return _fallback_local()

        try:
            client_kwargs: dict[str, Any] = {"timeout": self._timeout_s}
            if self._transport is not None:
                client_kwargs["transport"] = self._transport
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.get(f"{self._base_url}/api/deep-report/selected-content", params=params)
                if response.status_code == 404:
                    return _fallback_local()
                response.raise_for_status()
                payload = response.json()
        except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.RequestError, ValueError) as exc:
            logger.warning("DeepResearch service query failed: task_id={} err={}, using local fallback", task_id, exc)
            return _fallback_local()

        return payload if isinstance(payload, dict) else _fallback_local()


def compact_deep_research_content(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Return a runtime-safe summary of DeepResearch selected content."""
    if not isinstance(payload, dict):
        return {}
    content = _dict(payload.get("content"))
    data = _dict(payload.get("data"))
    content_json = _dict(data.get("content_json") or payload.get("content_json"))
    summary = _selected_summary(content_json) or _text(content.get("summary") or payload.get("summary"))
    markdown = _text(data.get("content_markdown") or payload.get("content_markdown") or content.get("content_markdown"))

    compact: dict[str, Any] = {}
    for key, value in (
        ("report_id", payload.get("report_id") or content.get("report_id")),
        ("content_id", payload.get("content_id") or content.get("id")),
        ("status", payload.get("status") or content.get("status")),
        ("title", payload.get("title") or content.get("title")),
        ("content_date", payload.get("content_date") or content.get("content_date")),
        ("version", payload.get("version") if payload.get("version") is not None else content.get("version")),
        ("summary", summary),
    ):
        if value not in (None, ""):
            compact[key] = value
    if markdown:
        compact["content_markdown_preview"] = markdown[:1500]
    if content_json:
        compact["selected_content_json"] = content_json
        compact["selected_content_preview"] = json.dumps(content_json, ensure_ascii=False)[:5000]
    return compact


def _selected_summary(content_json: dict[str, Any]) -> str:
    overview = _dict(content_json.get("overview_json"))
    decode = _dict(content_json.get("decode_json"))
    secret = _dict(content_json.get("secret_json"))

    skin_attribute = _dict(overview.get("skinAttribute"))
    stage = _text(skin_attribute.get("stage") or skin_attribute.get("skinAgeStage"))
    tone = _text(skin_attribute.get("tone") or skin_attribute.get("skinTone"))
    skin_type = _text(skin_attribute.get("skinType") or skin_attribute.get("type"))

    signal_names: list[str] = []
    signals = decode.get("signals")
    if isinstance(signals, list):
        for item in signals[:5]:
            if isinstance(item, dict):
                name = _text(item.get("name") or item.get("label"))
                if name:
                    signal_names.append(name)

    parts: list[str] = []
    profile_bits = " / ".join(bit for bit in (stage, tone, skin_type) if bit)
    if profile_bits:
        parts.append(profile_bits)
    if signal_names:
        parts.append("重点信号：" + "、".join(signal_names))
    morning_title = _text(secret.get("morningTitle"))
    evening_title = _text(secret.get("eveningTitle"))
    if morning_title or evening_title:
        parts.append("包含晨间/晚间护理建议")
    return "；".join(parts)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _required_text(value: Any, field: str) -> str:
    text = _text(value)
    if not text:
        raise ValueError(f"{field} is required")
    return text
