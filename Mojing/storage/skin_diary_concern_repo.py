"""SkinDiaryConcernRepository — 用户主诉的肌肤日记当前关注。

这张表只保存「用户主诉关注 / 复核确认关注」这类会话承接信息，
不把它混同为图片检测结论。肌肤日记子 Agent 会把这些关注注入
动态上下文，用于后续确认、护理步骤和观察提醒。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from Mojing.storage.database import Database


class SkinDiaryConcernRepository:
    """读写 nb_skin_diary_current_concerns。"""

    def __init__(self, db: "Database") -> None:
        self._db = db

    async def upsert(
        self,
        tenant_key: str,
        *,
        label: str,
        issue_type: str = "",
        body_part: str = "",
        sensation: str = "",
        source: str = "user_claim",
        status: str = "pending_confirmation",
        evidence: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        """按 tenant + normalized label 原子更新当前关注；不存在则新建。"""
        normalized = _normalize_concern(
            tenant_key=tenant_key,
            label=label,
            issue_type=issue_type,
            body_part=body_part,
            sensation=sensation,
            source=source,
            status=status,
            evidence=evidence,
            note=note,
        )
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        confirmed_at = now if normalized["status"] == "confirmed" else None

        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO nb_skin_diary_current_concerns
                        (tenant_key, label, active_label_key, issue_type, body_part,
                         sensation, source, status, evidence, note, created_at,
                         updated_at, confirmed_at, deleted)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0)
                    ON DUPLICATE KEY UPDATE
                        label = VALUES(label),
                        issue_type = VALUES(issue_type),
                        body_part = VALUES(body_part),
                        sensation = VALUES(sensation),
                        source = VALUES(source),
                        status = VALUES(status),
                        evidence = VALUES(evidence),
                        note = VALUES(note),
                        updated_at = VALUES(updated_at),
                        confirmed_at = COALESCE(VALUES(confirmed_at), confirmed_at),
                        id = LAST_INSERT_ID(id)
                    """,
                    (
                        tenant_key,
                        normalized["label"],
                        normalized["active_label_key"],
                        normalized["issue_type"],
                        normalized["body_part"],
                        normalized["sensation"],
                        normalized["source"],
                        normalized["status"],
                        normalized["evidence"],
                        normalized["note"],
                        now,
                        now,
                        confirmed_at,
                    ),
                )
                concern_id = int(getattr(cur, "lastrowid", 0) or 0)

        return {
            "id": concern_id,
            **normalized,
            "updated_at": now,
            "confirmed_at": confirmed_at,
        }

    async def list_active(self, tenant_key: str, *, limit: int = 5) -> list[dict[str, Any]]:
        """返回最近的当前关注，按更新时间倒序，label 去重。"""
        fetch_limit = max(1, min(int(limit) * 3, 50))
        async with self._db.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, label, issue_type, body_part, sensation, source,
                           status, evidence, note, updated_at, confirmed_at
                    FROM nb_skin_diary_current_concerns
                    WHERE tenant_key = %s AND deleted = 0
                    ORDER BY updated_at DESC, id DESC
                    LIMIT %s
                    """,
                    (tenant_key, fetch_limit),
                )
                rows = await cur.fetchall()

        seen: set[str] = set()
        concerns: list[dict[str, Any]] = []
        for row in rows:
            label = str(row[1] or "").strip()
            key = _label_key(label)
            if not label or key in seen:
                continue
            seen.add(key)
            concerns.append({
                "id": int(row[0] or 0),
                "label": label,
                "issue_type": row[2] or "",
                "body_part": row[3] or "",
                "sensation": row[4] or "",
                "source": row[5] or "user_claim",
                "status": row[6] or "pending_confirmation",
                "evidence": row[7] or "",
                "note": row[8] or "",
                "updated_at": str(row[9]) if row[9] else "",
                "confirmed_at": str(row[10]) if row[10] else "",
            })
            if len(concerns) >= limit:
                break
        return concerns


def _normalize_concern(
    *,
    tenant_key: str,
    label: str,
    issue_type: str = "",
    body_part: str = "",
    sensation: str = "",
    source: str = "user_claim",
    status: str = "pending_confirmation",
    evidence: str = "",
    note: str = "",
) -> dict[str, str]:
    if not tenant_key.strip():
        raise ValueError("tenant_key is required")

    clean_label = _clip(label, 64)
    if not clean_label:
        clean_label = _clip(" ".join(p for p in [body_part, issue_type] if p).strip(), 64)
    if not clean_label:
        raise ValueError("label is required")

    normalized_source = source if source in {"user_claim", "image_review", "mixed"} else "user_claim"
    normalized_status = status if status in {"pending_confirmation", "confirmed"} else "pending_confirmation"

    return {
        "label": clean_label,
        "active_label_key": _label_key(clean_label),
        "issue_type": _clip(issue_type, 64),
        "body_part": _clip(body_part, 64),
        "sensation": _clip(sensation, 128),
        "source": normalized_source,
        "status": normalized_status,
        "evidence": _clip(evidence, 500),
        "note": _clip(note, 500),
    }


def _clip(value: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _label_key(value: str) -> str:
    return " ".join(str(value or "").strip().lower().split())[:128]
