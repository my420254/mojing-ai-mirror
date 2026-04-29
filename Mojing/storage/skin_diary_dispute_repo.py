"""SkinDiaryDisputeRepository — 肌肤日记检测异议状态机持久化。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from Mojing.storage.database import Database


class SkinDiaryDisputeRepository:
    """读写当前活跃的检测异议流程状态。"""

    def __init__(self, db: "Database") -> None:
        self._db = db

    async def get_active(self, tenant_key: str, session_key: str) -> dict[str, Any] | None:
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, tenant_key, session_key, issue, issue_type, body_part,
                           asked_count, refused, retake_invited, retake_received,
                           stage, concern_confirmed, concern_recorded,
                           last_user_message, last_assistant_reply, updated_at
                    FROM nb_skin_diary_detection_disputes
                    WHERE tenant_key = %s
                      AND session_key = %s
                      AND active_key = 'active'
                      AND deleted = 0
                    LIMIT 1
                    """,
                    (tenant_key, session_key),
                )
                row = await cur.fetchone()
        return _row_to_state(row) if row else None

    async def ensure_active(
        self,
        tenant_key: str,
        session_key: str,
        *,
        issue: str = "检测异议",
        issue_type: str = "",
        body_part: str = "",
        stage: str = "questioning",
        last_user_message: str = "",
    ) -> dict[str, Any]:
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        normalized_stage = _normalize_stage(stage)
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO nb_skin_diary_detection_disputes
                        (tenant_key, session_key, active_key, issue, issue_type, body_part,
                         asked_count, refused, retake_invited, retake_received,
                         stage, concern_confirmed, concern_recorded,
                         last_user_message, last_assistant_reply,
                         created_at, updated_at, deleted)
                    VALUES (%s, %s, 'active', %s, %s, %s,
                            0, 0, 0, 0,
                            %s, 0, 0,
                            %s, '', %s, %s, 0)
                    ON DUPLICATE KEY UPDATE
                        issue = IF(issue = '' OR issue = '检测异议', VALUES(issue), issue),
                        issue_type = IF(issue_type = '', VALUES(issue_type), issue_type),
                        body_part = IF(body_part = '', VALUES(body_part), body_part),
                        last_user_message = VALUES(last_user_message),
                        updated_at = VALUES(updated_at),
                        id = LAST_INSERT_ID(id)
                    """,
                    (
                        tenant_key,
                        session_key,
                        _clip(issue, 128) or "检测异议",
                        _clip(issue_type, 64),
                        _clip(body_part, 64),
                        normalized_stage,
                        _clip(last_user_message, 1000),
                        now,
                        now,
                    ),
                )

        state = await self.get_active(tenant_key, session_key)
        if state is None:
            raise RuntimeError("failed to create active skin diary dispute state")
        return state

    async def update_active(
        self,
        tenant_key: str,
        session_key: str,
        **patch: Any,
    ) -> dict[str, Any] | None:
        allowed = {
            "issue", "issue_type", "body_part", "asked_count", "refused",
            "retake_invited", "retake_received", "stage", "concern_confirmed",
            "concern_recorded", "last_user_message", "last_assistant_reply",
        }
        assignments: list[str] = []
        params: list[Any] = []
        for key, value in patch.items():
            if key not in allowed:
                continue
            assignments.append(f"{key} = %s")
            if key in {"refused", "retake_invited", "retake_received", "concern_confirmed", "concern_recorded"}:
                params.append(1 if value else 0)
            elif key == "asked_count":
                params.append(max(0, min(int(value or 0), 3)))
            elif key == "stage":
                params.append(_normalize_stage(str(value or "questioning")))
            else:
                params.append(_clip(str(value or ""), 1000 if key.startswith("last_") else 128))

        if not assignments:
            return await self.get_active(tenant_key, session_key)

        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        assignments.append("updated_at = %s")
        params.append(now)
        params.extend([tenant_key, session_key])

        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"""
                    UPDATE nb_skin_diary_detection_disputes
                    SET {', '.join(assignments)}
                    WHERE tenant_key = %s
                      AND session_key = %s
                      AND active_key = 'active'
                      AND deleted = 0
                    """,
                    tuple(params),
                )
        return await self.get_active(tenant_key, session_key)

    async def close_active(
        self,
        tenant_key: str,
        session_key: str,
        *,
        concern_confirmed: bool = False,
        last_user_message: str = "",
        last_assistant_reply: str = "",
    ) -> None:
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE nb_skin_diary_detection_disputes
                    SET active_key = NULL,
                        stage = 'closed',
                        concern_confirmed = %s,
                        last_user_message = %s,
                        last_assistant_reply = %s,
                        closed_at = %s,
                        updated_at = %s
                    WHERE tenant_key = %s
                      AND session_key = %s
                      AND active_key = 'active'
                      AND deleted = 0
                    """,
                    (
                        1 if concern_confirmed else 0,
                        _clip(last_user_message, 1000),
                        _clip(last_assistant_reply, 1000),
                        now,
                        now,
                        tenant_key,
                        session_key,
                    ),
                )


def _row_to_state(row: Any) -> dict[str, Any]:
    return {
        "id": int(row[0] or 0),
        "tenant_key": row[1] or "",
        "session_key": row[2] or "",
        "issue": row[3] or "检测异议",
        "issue_type": row[4] or "",
        "body_part": row[5] or "",
        "asked_count": int(row[6] or 0),
        "refused": bool(row[7]),
        "retake_invited": bool(row[8]),
        "retake_received": bool(row[9]),
        "stage": row[10] or "questioning",
        "concern_confirmed": bool(row[11]),
        "concern_recorded": bool(row[12]),
        "last_user_message": row[13] or "",
        "last_assistant_reply": row[14] or "",
        "updated_at": str(row[15]) if row[15] else "",
    }


def _normalize_stage(stage: str) -> str:
    valid = {
        "questioning", "current_review", "confirmation", "retake_invited",
        "retake_review", "fallback", "concern_confirmation", "closed",
    }
    return stage if stage in valid else "questioning"


def _clip(value: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]
