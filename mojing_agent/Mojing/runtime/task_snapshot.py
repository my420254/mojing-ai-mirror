from __future__ import annotations

import json
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

from loguru import logger

from Mojing.services._pg_helpers import is_uuid, parse_json_dict

_CURRENT_TURN_TASK_SNAPSHOT: ContextVar[TurnTaskSnapshot | None] = ContextVar(
    "mojing_current_turn_task_snapshot", default=None
)

_SNAPSHOT_CTE_SQL = """
WITH latest_media AS (
    SELECT
        media_id AS job_id,
        COALESCE(tenant_key, user_id::text) AS tenant_key,
        session_id AS session_key,
        image_id,
        media_url AS image_ref,
        latest_analysis_status AS status,
        request_payload_json,
        created_at,
        updated_at,
        last_error,
        completed_at
    FROM backend.media_assets
    WHERE user_id = $1::uuid
      AND media_type = 'image'
      AND deleted = FALSE
    ORDER BY created_at DESC
    LIMIT 1
),
latest_tasks AS (
    SELECT DISTINCT ON (task_type)
        task_id,
        task_type,
        stream_name,
        COALESCE(tenant_key, user_id) AS tenant_key,
        session_id AS session_key,
        dedupe_key AS scope_key,
        trace_id,
        service_role,
        tool_name,
        status,
        attempt,
        max_attempts,
        input_json AS payload_json,
        output_json,
        business_ref_type,
        business_ref_id,
        output_summary AS summary,
        last_error,
        created_at,
        updated_at,
        completed_at
    FROM agent.agent_runtime_tasks
    WHERE COALESCE(tenant_key, user_id) = $2
      AND deleted = FALSE
    ORDER BY task_type, updated_at DESC, created_at DESC
),
pending_events AS (
    SELECT
        event_id,
        COALESCE(tenant_key, user_id) AS tenant_key,
        session_id AS session_key,
        task_id,
        task_type,
        activation_kind,
        status,
        source_session_id AS source_session_key,
        business_ref_type,
        business_ref_id,
        summary,
        reminder_text,
        dedupe_key,
        payload_json,
        created_at,
        updated_at
    FROM agent.agent_completion_events
    WHERE COALESCE(tenant_key, user_id) = $2
      AND status = 'pending'
      AND deleted = FALSE
    ORDER BY created_at ASC
    LIMIT 20
)
SELECT
    (SELECT row_to_json(m) FROM latest_media m) AS latest_media_json,
    COALESCE((SELECT json_agg(t) FROM latest_tasks t), '[]'::json) AS latest_tasks_json,
    COALESCE((SELECT json_agg(e) FROM pending_events e), '[]'::json) AS pending_events_json
"""


@dataclass(frozen=True, slots=True)
class TurnTaskSnapshot:
    """单轮热路径只读任务与媒体快照（单次 SQL 往返拉取媒体、各类型最新任务及待处理完成事件）。"""

    tenant_key: str
    session_key: str
    latest_image_job: dict[str, Any] | None
    latest_tasks_by_type: dict[str, dict[str, Any]]
    pending_events: tuple[dict[str, Any], ...]

    @classmethod
    def empty(cls, *, tenant_key: str = "", session_key: str = "") -> TurnTaskSnapshot:
        return cls(
            tenant_key=tenant_key,
            session_key=session_key,
            latest_image_job=None,
            latest_tasks_by_type={},
            pending_events=(),
        )

    @classmethod
    async def fetch(
        cls,
        db: Any,
        *,
        tenant_key: str,
        session_key: str = "",
    ) -> TurnTaskSnapshot:
        clean_tenant = str(tenant_key or "").strip()
        clean_session = str(session_key or "").strip()
        if db is None or not clean_tenant or not is_uuid(clean_tenant):
            return cls.empty(tenant_key=clean_tenant, session_key=clean_session)

        acq = getattr(db, "acquire_readonly", None)
        ctx = acq(tenant_key=clean_tenant) if callable(acq) else db.acquire()
        try:
            async with ctx as conn:
                row = await conn.fetchrow(_SNAPSHOT_CTE_SQL, clean_tenant, clean_tenant)
        except Exception as exc:
            logger.warning("TurnTaskSnapshot.fetch failed tenant={}: {}", clean_tenant, exc)
            return cls.empty(tenant_key=clean_tenant, session_key=clean_session)

        if row is None:
            return cls.empty(tenant_key=clean_tenant, session_key=clean_session)

        raw_media = _decode_json_obj(row.get("latest_media_json"))
        media_job = _normalize_media_job(raw_media) if raw_media else None

        tasks_by_type: dict[str, dict[str, Any]] = {}
        for item in _decode_json_list(row.get("latest_tasks_json")):
            if isinstance(item, dict):
                ttype = str(item.get("task_type") or "").strip()
                if ttype and ttype not in tasks_by_type:
                    tasks_by_type[ttype] = _normalize_task_row(item)

        events = tuple(
            _normalize_event_row(item)
            for item in _decode_json_list(row.get("pending_events_json"))
            if isinstance(item, dict)
        )
        return cls(
            tenant_key=clean_tenant,
            session_key=clean_session,
            latest_image_job=media_job,
            latest_tasks_by_type=tasks_by_type,
            pending_events=events,
        )

    def latest_task(self, task_type: Any) -> dict[str, Any] | None:
        return self.latest_tasks_by_type.get(str(task_type or "").strip())

    def oldest_pending_event(
        self,
        *,
        activation_kinds: tuple[str, ...] | set[str] | list[str],
        session_key: str | None = None,
    ) -> dict[str, Any] | None:
        allowed = {str(k) for k in activation_kinds}
        clean_session = str(session_key or "").strip()
        for evt in self.pending_events:
            if str(evt.get("activation_kind") or "") not in allowed:
                continue
            if clean_session and str(evt.get("session_key") or "").strip() not in (
                "",
                clean_session,
            ):
                continue
            return evt
        return None


def set_turn_task_snapshot(snapshot: TurnTaskSnapshot | None) -> Token[TurnTaskSnapshot | None]:
    return _CURRENT_TURN_TASK_SNAPSHOT.set(snapshot)


def reset_turn_task_snapshot(token: Token[TurnTaskSnapshot | None]) -> None:
    _CURRENT_TURN_TASK_SNAPSHOT.reset(token)


def current_turn_task_snapshot(tenant_key: str = "") -> TurnTaskSnapshot | None:
    snap = _CURRENT_TURN_TASK_SNAPSHOT.get()
    if snap is None:
        return None
    clean_t = str(tenant_key or "").strip()
    if clean_t and snap.tenant_key != clean_t:
        return None
    return snap


async def get_turn_task_snapshot(
    db: Any,
    *,
    tenant_key: str,
    session_key: str = "",
) -> TurnTaskSnapshot:
    existing = current_turn_task_snapshot(tenant_key)
    if existing is not None:
        return existing
    return await TurnTaskSnapshot.fetch(db, tenant_key=tenant_key, session_key=session_key)


def _decode_json_obj(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None
    return None


def _decode_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except ValueError:
            return []
    return []


def _normalize_media_job(row: dict[str, Any]) -> dict[str, Any]:
    req_payload = parse_json_dict(row.get("request_payload_json"))
    return {
        "job_id": str(row.get("job_id") or ""),
        "tenant_key": str(row.get("tenant_key") or ""),
        "session_key": str(row.get("session_key") or ""),
        "image_id": str(row.get("image_id") or ""),
        "image_ref": str(row.get("image_ref") or ""),
        "status": str(row.get("status") or "uploaded"),
        "request_payload": req_payload,
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "last_error": row.get("last_error"),
        "completed_at": row.get("completed_at"),
    }


def _normalize_task_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "payload": parse_json_dict(row.get("payload_json")),
        "output": parse_json_dict(row.get("output_json")),
    }


def _normalize_event_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "payload": parse_json_dict(row.get("payload_json")),
    }
