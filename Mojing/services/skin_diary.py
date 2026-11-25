"""外部肌肤日记服务(SkinDiary)客户端与读取适配器。"""

from __future__ import annotations

from typing import Any

from loguru import logger

from Mojing.services._pg_helpers import is_uuid as _is_uuid
from Mojing.services._pg_helpers import parse_json_dict


class DiaryQueryError(RuntimeError):
    """本地肌肤日记查询异常：调用方绝不能将数据库异常误判为“当日日记缺失”。"""


class SkinDiaryServiceClient:
    """从 PostgreSQL 或外部 SkinDiary HTTP 接口读取由日记服务归属的内容正文。"""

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
        self._local_diaries: dict[str, dict[str, Any]] = {}

    def register_local_diary(self, diary_id: str, diary: dict[str, Any]) -> None:
        self._local_diaries[str(diary_id)] = diary
        task_id = str(diary.get("task_id") or "").strip()
        if task_id:
            self._local_diaries[task_id] = diary

    @property
    def enabled(self) -> bool:
        return bool(self._db is not None or self._base_url)

    async def get_service_contents_by_request(
        self,
        *,
        task_id: str,
        user_id: str,
        session_id: str,
        message_id: str,
    ) -> dict[str, Any]:
        clean_task_id = _required_text(task_id, "task_id")
        clean_user_id = _required_text(user_id, "user_id")

        if self._db is not None and _is_uuid(clean_user_id):
            try:
                pg_res = await self._pg_get_by_task(task_id=clean_task_id, user_id=clean_user_id)
            except DiaryQueryError:
                return _failure("query_failed", "肌肤日记查询失败")
            if pg_res is not None:
                return pg_res

        diary = self._local_diaries.get(clean_task_id)
        if diary is not None:
            return {
                "ok": True,
                "matched": True,
                "count": 1,
                "service_contents": [
                    {
                        "id": diary.get("diary_id") or clean_task_id,
                        "content": {"content_type": "skin_diary", **diary},
                    }
                ],
            }

        if self._db is not None:
            return {"ok": False, "matched": False, "count": 0, "service_contents": []}

        if not self._base_url:
            return {"ok": False, "matched": False, "count": 0, "service_contents": [], "disabled": True}

        params = {
            "task_id": clean_task_id,
            "user_id": clean_user_id,
            "session_id": _required_text(session_id, "session_id"),
            "message_id": _required_text(message_id, "message_id"),
        }
        try:
            import httpx
        except ImportError:
            return _failure("dependency_missing", "httpx is required")

        try:
            from Mojing.infra.circuit_breaker import (
                CircuitBreaker,
                CircuitBreakerOpenException,
            )

            breaker = getattr(self, "_circuit_breaker", None)
            if breaker is None:
                breaker = CircuitBreaker(name="skin_diary")
                self._circuit_breaker = breaker

            client_kwargs: dict[str, Any] = {"timeout": self._timeout_s, "trust_env": False}
            if self._transport is not None:
                client_kwargs["transport"] = self._transport

            async def _fetch() -> Any:
                async with httpx.AsyncClient(**client_kwargs) as client:
                    response = await client.get(
                        f"{self._base_url}/service-contents/by-request", params=params
                    )
                    response.raise_for_status()
                    return response.json()

            payload = await breaker.call(_fetch)
        except CircuitBreakerOpenException:
            logger.warning("SkinDiary circuit open: task_id={}", clean_task_id)
            return _failure("circuit_open", "SkinDiary service circuit breaker is open")
        except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.RequestError, ValueError) as exc:
            if isinstance(exc, httpx.TimeoutException):
                return _failure("timeout", "SkinDiary service query timed out")
            elif isinstance(exc, httpx.HTTPStatusError):
                return _failure("http_error", f"SkinDiary service returned HTTP {exc.response.status_code}")
            elif isinstance(exc, httpx.RequestError):
                logger.warning("SkinDiary service query failed: {}", exc)
                return _failure("request_error", "SkinDiary service query failed")
            return _failure("invalid_response", "SkinDiary service returned invalid JSON")

        if not isinstance(payload, dict):
            return _failure("invalid_response", "SkinDiary service response must be a JSON object")
        return payload

    async def _pg_get_by_task(self, *, task_id: str, user_id: str) -> dict[str, Any] | None:
        sql = """
            SELECT diary_id, payload_json
            FROM backend.skin_diaries
            WHERE task_id = $1 AND user_id = $2::uuid AND deleted = FALSE
            ORDER BY created_at DESC
            LIMIT 1
        """
        try:
            acq = getattr(self._db, "acquire_readonly", None) or self._db.acquire
            async with acq() as conn:
                row = await conn.fetchrow(sql, task_id, user_id)
        except Exception as exc:
            logger.warning("PG skin_diaries lookup failed: {}", exc)
            raise DiaryQueryError("skin diary query failed") from exc
        if row is None:
            return None
        payload = parse_json_dict(row.get("payload_json"))
        return {
            "ok": True,
            "matched": True,
            "count": 1,
            "service_contents": [
                {
                    "id": str(row.get("diary_id") or task_id),
                    "content": {"content_type": "skin_diary", **payload},
                }
            ],
        }

    async def get_latest_result_for_task(
        self,
        task: Any,
        *,
        tenant_key: str,
    ) -> dict[str, Any] | None:
        query = _service_query_from_task(task, tenant_key=tenant_key)
        if query is None:
            return None
        response = await self.get_service_contents_by_request(**query)
        if str(response.get("status") or "") == "query_failed":
            raise DiaryQueryError(str(response.get("error") or "skin diary query failed"))
        if not response.get("ok"):
            return None
        return latest_result_from_service_contents(response.get("service_contents"))


def latest_result_from_service_contents(contents: Any) -> dict[str, Any] | None:
    if not isinstance(contents, list) or not contents:
        return None
    row = next(
        (
            item for item in contents
            if isinstance(item, dict)
            and _dict(item.get("content")).get("content_type") == "skin_diary"
        ),
        None,
    )
    if row is None:
        row = next((item for item in contents if isinstance(item, dict)), None)
    if not isinstance(row, dict):
        return None

    content = _dict(row.get("content"))
    data = _dict(row.get("data"))
    identity = _dict(row.get("identity"))
    timestamps = _dict(row.get("timestamps"))
    content_json = _dict(data.get("content_json"))
    display = _dict(content_json.get("display"))
    result_payload = _dict(content_json.get("result"))
    if not display:
        display = _dict(result_payload.get("display_result")) or result_payload

    return {
        "result_id": identity.get("id") or row.get("id") or "",
        "version": data.get("version") or "",
        "state": result_payload.get("state") or display.get("state") or content.get("state") or "",
        "summary": content.get("summary") or display.get("summary") or result_payload.get("summary") or "",
        "analyzed_at": result_payload.get("analyzed_at") or timestamps.get("created_at") or "",
        "diary_date": content.get("content_date") or result_payload.get("diary_date") or "",
        "diary_slot": content.get("content_slot") or result_payload.get("diary_slot") or "",
        "generation_reason": content.get("generation_reason") or result_payload.get("generation_reason") or "",
        "morning_steps": _list(display.get("morning_steps") or result_payload.get("morning_steps")),
        "evening_steps": _list(display.get("evening_steps") or result_payload.get("evening_steps")),
        "chips": _list(display.get("chips") or result_payload.get("chips")),
        "raw_service_content": row,
    }


def _service_query_from_task(task: Any, *, tenant_key: str) -> dict[str, str] | None:
    if task is None:
        return None
    payload = _task_payload(task)
    task_id = _task_text(task, "task_id")
    user_id = _task_text(task, "tenant_key") or _task_text(task, "user_id") or tenant_key
    session_id = (
        _text(payload.get("session_id"))
        or _text(payload.get("origin_session_key"))
        or _task_text(task, "session_key")
        or _text(payload.get("session_key"))
    )
    message_id = _text(payload.get("message_id")) or task_id
    if not task_id or not user_id or not session_id or not message_id:
        return None
    return {
        "task_id": task_id,
        "user_id": user_id,
        "session_id": session_id,
        "message_id": message_id,
    }


def _task_payload(task: Any) -> dict[str, Any]:
    value = _task_value(task, "payload")
    if not isinstance(value, dict):
        value = _task_value(task, "input_json")
    return value if isinstance(value, dict) else {}


def _task_text(task: Any, key: str) -> str:
    return _text(_task_value(task, key))


def _task_value(task: Any, key: str) -> Any:
    if isinstance(task, dict):
        return task.get(key)
    return getattr(task, key, None)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[dict]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return str(value or "").strip()


def _required_text(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} is required")
    return text


def _failure(status: str, error: str) -> dict[str, Any]:
    return {"ok": False, "matched": False, "count": 0, "service_contents": [], "status": status, "error": error}
