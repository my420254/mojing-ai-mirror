"""外部深度护肤研究服务(DeepResearch)客户端与只读存储读取接口。"""

from __future__ import annotations

import json
from typing import Any

from loguru import logger

from Mojing.services._pg_helpers import is_uuid as _is_uuid
from Mojing.services._pg_helpers import parse_json_dict


class ReportQueryError(RuntimeError):
    """本地深度报告查询异常：调用方绝不能将查询失败误判为“用户尚无报告”。"""


class DeepResearchServiceClient:
    """从本地 PostgreSQL 或外部 DeepResearch API 读取其归属管理的报告正文快照。"""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_s: float = 5.0,
        transport: Any | None = None,
        db: Any | None = None,
    ) -> None:
        self._base_url = str(base_url or "").strip().rstrip("/")
        self._timeout_s = max(1.0, float(timeout_s or 5.0))
        self._transport = transport
        self._db = db
        self._local_reports: dict[str, dict[str, Any]] = {}

    def register_local_report(self, report_id: str, report: dict[str, Any]) -> None:
        self._local_reports[str(report_id)] = report
        task_id = str(report.get("task_id") or "").strip()
        if task_id:
            self._local_reports[task_id] = report

    @property
    def enabled(self) -> bool:
        return bool(self._db is not None or self._base_url)

    async def get_service_content(
        self,
        *,
        task_id: str,
        user_id: str,
        session_id: str,
        message_id: str,
    ) -> dict[str, Any] | None:
        clean_task_id = _required_text(task_id, "task_id")
        clean_user_id = _required_text(user_id, "user_id")

        if self._db is not None and _is_uuid(clean_user_id):
            pg_row = await self._pg_get_by_task(
                task_id=clean_task_id, user_id=clean_user_id
            )
            if pg_row is not None:
                return pg_row

        local = self._local_reports.get(clean_task_id)
        if local:
            return {
                "report_id": local.get("report_id") or clean_task_id,
                "content_id": local.get("report_id") or clean_task_id,
                "status": "completed",
                "title": local.get("title") or "深度护肤分析报告",
                "summary": local.get("summary") or "深度分析报告已生成",
                "content": local,
                "data": {
                    "content_markdown": local.get("content_markdown") or "",
                },
            }

        if self._db is not None:
            return None

        if not self._base_url:
            return None
        params = {
            "task_id": clean_task_id,
            "user_id": clean_user_id,
            "session_id": _required_text(session_id, "session_id"),
            "message_id": _required_text(message_id, "message_id"),
        }
        try:
            import httpx
        except ImportError:
            logger.warning("DeepResearch service query skipped: httpx is required")
            return None

        try:
            from Mojing.infra.circuit_breaker import (
                CircuitBreaker,
                CircuitBreakerOpenException,
            )

            breaker = getattr(self, "_circuit_breaker", None)
            if breaker is None:
                breaker = CircuitBreaker(name="deep_research")
                self._circuit_breaker = breaker

            client_kwargs: dict[str, Any] = {"timeout": self._timeout_s, "trust_env": False}
            if self._transport is not None:
                client_kwargs["transport"] = self._transport

            async def _fetch() -> dict[str, Any] | None:
                async with httpx.AsyncClient(**client_kwargs) as client:
                    response = await client.get(
                        f"{self._base_url}/api/deep-report/selected-content", params=params
                    )
                    if response.status_code == 404:
                        return None
                    response.raise_for_status()
                    return response.json()

            payload = await breaker.call(_fetch)
            if payload is None:
                return None
        except CircuitBreakerOpenException:
            logger.warning("DeepResearch circuit open: task_id={}", clean_task_id)
            return None
        except (
            httpx.TimeoutException,
            httpx.HTTPStatusError,
            httpx.RequestError,
            ValueError,
        ) as exc:
            logger.warning(
                "DeepResearch service query failed: task_id={} err={}",
                clean_task_id,
                exc,
            )
            return None

        return payload if isinstance(payload, dict) else None

    async def _pg_get_by_task(
        self, *, task_id: str, user_id: str
    ) -> dict[str, Any] | None:
        sql = """
            SELECT report_id, title, summary, content_md, payload_json
            FROM backend.deep_reports
            WHERE task_id = $1 AND user_id = $2::uuid AND deleted = FALSE
            ORDER BY created_at DESC
            LIMIT 1
        """
        try:
            acq = getattr(self._db, "acquire_readonly", None) or self._db.acquire
            async with acq() as conn:
                row = await conn.fetchrow(sql, task_id, user_id)
        except Exception as exc:
            logger.warning("PG deep_reports lookup failed: {}", exc)
            raise ReportQueryError("deep report query failed") from exc
        if row is None:
            return None
        payload = parse_json_dict(row.get("payload_json"))
        return {
            "report_id": str(row.get("report_id") or task_id),
            "content_id": str(row.get("report_id") or task_id),
            "status": "completed",
            "title": str(row.get("title") or ""),
            "summary": str(row.get("summary") or ""),
            "content": payload,
            "data": {
                "content_markdown": str(
                    row.get("content_md") or payload.get("content") or ""
                ),
            },
        }


def compact_deep_research_content(payload: dict[str, Any] | None) -> dict[str, Any]:
    """生成面向 Agent 运行时安全注入的深度报告精简摘要视图。"""
    if not isinstance(payload, dict):
        return {}
    content = _dict(payload.get("content"))
    data = _dict(payload.get("data"))
    content_json = _dict(data.get("content_json") or payload.get("content_json"))
    summary = _selected_summary(content_json) or _text(
        content.get("summary") or payload.get("summary")
    )
    markdown = _text(
        data.get("content_markdown")
        or payload.get("content_markdown")
        or content.get("content_markdown")
    )

    compact: dict[str, Any] = {}
    for key, value in (
        ("report_id", payload.get("report_id") or content.get("report_id")),
        ("content_id", payload.get("content_id") or content.get("id")),
        ("status", payload.get("status") or content.get("status")),
        ("title", payload.get("title") or content.get("title")),
        ("content_date", payload.get("content_date") or content.get("content_date")),
        (
            "version",
            payload.get("version")
            if payload.get("version") is not None
            else content.get("version"),
        ),
        ("summary", summary),
    ):
        if value not in (None, ""):
            compact[key] = value
    if markdown:
        compact["content_markdown_preview"] = markdown[:1500]
    if content_json:
        compact["selected_content_json"] = content_json
        compact["selected_content_preview"] = json.dumps(
            content_json, ensure_ascii=False
        )[:5000]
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
