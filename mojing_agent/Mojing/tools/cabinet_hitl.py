from __future__ import annotations

import json
import re
import uuid
from typing import Any

from Mojing.delivery.cards import info_card
from Mojing.infra.user_read_cache import invalidate_cached_cabinet

CABINET_HITL_ACTION_DELETE = "skincare_cabinet_delete"
CABINET_HITL_ACTION_REPLACE = "skincare_cabinet_replace"
CABINET_CARD_DELETE_PREFIX = "skincare_cabinet:delete:"
CABINET_CARD_REPLACE_PREFIX = "skincare_cabinet:replace:"
CABINET_HITL_APPROVE_OPTIONS = frozenset({"confirm_delete", "confirm_replace"})
CABINET_HITL_REJECT_OPTIONS = frozenset({"keep", "cancel_replace"})

_DEVICE_APPROVE_PHRASES = frozenset(
    {
        "确认移出",
        "确认移除",
        "确认删除",
        "确认删掉",
        "确认替换",
        "确认更换",
        "好的确认移出",
        "好的确认移除",
        "好的确认删除",
        "好的确认替换",
        "好的确认更换",
        "移出吧",
        "移除吧",
        "删掉吧",
        "替换吧",
        "换掉吧",
    }
)
_DEVICE_REJECT_PHRASES = frozenset(
    {
        "先保留",
        "先不换",
        "先不删",
        "取消移出",
        "取消移除",
        "取消删除",
        "取消替换",
        "保留吧",
        "不换了",
        "不删了",
        "算了先保留",
        "算了先不换",
    }
)
_PUNCT_STRIP_RE = re.compile(r"[\s,，.。!！?？~～、:：;；「」『』\"']+")


def is_cabinet_hitl_card_decision(card_id: str, option_id: str) -> bool:
    clean_card = str(card_id or "").strip()
    clean_option = str(option_id or "").strip()
    if clean_card.startswith(CABINET_CARD_DELETE_PREFIX):
        return clean_option in {"confirm_delete", "keep"}
    if clean_card.startswith(CABINET_CARD_REPLACE_PREFIX):
        return clean_option in {"confirm_replace", "cancel_replace"}
    return False


def parse_device_cabinet_hitl_decision(message: str) -> bool | None:
    normalized = _PUNCT_STRIP_RE.sub("", str(message or "").strip())
    if not normalized:
        return None
    if normalized in _DEVICE_APPROVE_PHRASES:
        return True
    if normalized in _DEVICE_REJECT_PHRASES:
        return False
    return None


def _parse_json_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {}
    return {}


async def create_cabinet_hitl_ticket(
    *,
    db: Any,
    approval_id: str,
    user_id: str,
    action_type: str,
    summary: str,
    payload: dict[str, Any],
) -> None:
    if db is None or not hasattr(db, "acquire"):
        raise RuntimeError("数据库实例不可用，无法创建护肤柜审批单")
    clean_approval_id = str(approval_id or "").strip()
    clean_user_id = str(user_id or "").strip()
    if not clean_approval_id or not clean_user_id:
        raise ValueError("approval_id 与 user_id 均不能为空")
    thread_id = f"cabinet_hitl:{clean_approval_id}"
    payload_text = json.dumps(payload, ensure_ascii=False)
    async with db.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO backend.hitl_approvals (
                approval_id, user_id, thread_id, task_id, action_type,
                summary, payload_json, status, decision_note, resolved_at
            ) VALUES (
                $1, $2::uuid, $3, $4, $5,
                $6, $7::jsonb, 'pending', '', NULL
            )
            ON CONFLICT (approval_id) DO UPDATE SET
                user_id = EXCLUDED.user_id,
                thread_id = EXCLUDED.thread_id,
                task_id = EXCLUDED.task_id,
                action_type = EXCLUDED.action_type,
                summary = EXCLUDED.summary,
                payload_json = EXCLUDED.payload_json,
                status = 'pending',
                decision_note = '',
                created_at = NOW(),
                resolved_at = NULL
            """,
            clean_approval_id,
            clean_user_id,
            thread_id,
            clean_approval_id,
            action_type,
            summary,
            payload_text,
        )


async def find_latest_pending_cabinet_hitl(
    *,
    db: Any,
    user_id: str,
    max_age_minutes: int = 15,
) -> dict[str, Any] | None:
    if db is None or not hasattr(db, "acquire") or not str(user_id or "").strip():
        return None
    ctx = (
        db.acquire_readonly(tenant_key=user_id)
        if hasattr(db, "acquire_readonly")
        else db.acquire()
    )
    async with ctx as conn:
        row = await conn.fetchrow(
            """
            SELECT approval_id, action_type, summary, payload_json
            FROM backend.hitl_approvals
            WHERE user_id = $1::uuid
              AND status = 'pending'
              AND action_type = ANY($2::text[])
              AND created_at >= NOW() - make_interval(mins => $3)
            ORDER BY created_at DESC
            LIMIT 1
            """,
            user_id,
            [CABINET_HITL_ACTION_DELETE, CABINET_HITL_ACTION_REPLACE],
            max(1, int(max_age_minutes)),
        )
    if not row:
        return None
    return {
        "approval_id": str(row["approval_id"]),
        "action_type": str(row["action_type"]),
        "summary": str(row["summary"] or ""),
        "payload": _parse_json_payload(row["payload_json"]),
    }


async def _rollback_pending_ticket(db: Any, approval_id: str, user_id: str) -> None:
    async with db.acquire() as conn:
        await conn.execute(
            """
            UPDATE backend.hitl_approvals
            SET status = 'pending',
                decision_note = '',
                resolved_at = NULL
            WHERE approval_id = $1
              AND user_id = $2::uuid
            """,
            approval_id,
            user_id,
        )


async def resolve_cabinet_hitl_action(
    *,
    db: Any,
    cabinet_service: Any,
    approval_id: str,
    user_id: str,
    approved: bool,
    decision_note: str = "",
) -> dict[str, Any]:
    if db is None or not hasattr(db, "acquire"):
        raise RuntimeError("数据库实例不可用，无法裁决护肤柜审批单")
    clean_approval_id = str(approval_id or "").strip()
    clean_user_id = str(user_id or "").strip()
    if not clean_approval_id or not clean_user_id:
        raise ValueError("approval_id 与 user_id 均不能为空")

    target_status = "approved" if approved else "rejected"
    async with db.acquire() as conn:
        claimed = await conn.fetchrow(
            """
            UPDATE backend.hitl_approvals
            SET status = $3,
                decision_note = $4,
                resolved_at = NOW()
            WHERE approval_id = $1
              AND user_id = $2::uuid
              AND status = 'pending'
            RETURNING action_type, summary, payload_json
            """,
            clean_approval_id,
            clean_user_id,
            target_status,
            str(decision_note or ""),
        )
        if claimed is None:
            existing = await conn.fetchrow(
                """
                SELECT status, action_type
                FROM backend.hitl_approvals
                WHERE approval_id = $1
                  AND user_id = $2::uuid
                """,
                clean_approval_id,
                clean_user_id,
            )
            if existing is None:
                return {
                    "found": False,
                    "already_resolved": False,
                    "approval_id": clean_approval_id,
                    "status": "not_found",
                    "committed": False,
                    "reply_text": "这项确认已失效或找不到对应记录，如果你还需要移出或替换护肤品，直接告诉我产品名字就好。",
                    "card": None,
                }
            return {
                "found": True,
                "already_resolved": True,
                "approval_id": clean_approval_id,
                "action_type": str(existing["action_type"] or ""),
                "status": str(existing["status"] or ""),
                "committed": False,
                "reply_text": "这项操作之前已经处理过了，无需重复确认。",
                "card": None,
            }

    action_type = str(claimed["action_type"] or "")
    payload = _parse_json_payload(claimed["payload_json"])

    if not approved:
        if action_type == CABINET_HITL_ACTION_DELETE:
            label = str(payload.get("product_name") or payload.get("product_id") or "这款护肤品")
            return {
                "found": True,
                "already_resolved": False,
                "approval_id": clean_approval_id,
                "action_type": action_type,
                "status": "rejected",
                "committed": False,
                "reply_text": f"好的，先帮你把【{label}】保留在护肤柜里。",
                "card": info_card(
                    card_id=f"{clean_approval_id}:kept",
                    source_kind="skincare_cabinet",
                    title="已保留产品",
                    body=f"【{label}】仍保留在你的护肤柜中。",
                ),
            }
        old_label = str(payload.get("old_product_name") or payload.get("old_product_id") or "原产品")
        return {
            "found": True,
            "already_resolved": False,
            "approval_id": clean_approval_id,
            "action_type": action_type,
            "status": "rejected",
            "committed": False,
            "reply_text": f"好的，先不替换，继续把【{old_label}】保留在护肤柜里。",
            "card": info_card(
                card_id=f"{clean_approval_id}:cancelled",
                source_kind="skincare_cabinet",
                title="已取消替换",
                body=f"【{old_label}】仍保留在你的护肤柜中。",
            ),
        }

    if cabinet_service is None:
        await _rollback_pending_ticket(db, clean_approval_id, clean_user_id)
        raise RuntimeError("护肤柜服务未初始化，无法执行审批落库")

    try:
        if action_type == CABINET_HITL_ACTION_DELETE:
            product_id = str(payload.get("product_id") or "").strip()
            label = str(payload.get("product_name") or product_id or "这款护肤品")
            deleted = await cabinet_service.delete_product(
                user_id=clean_user_id,
                product_id=product_id,
            )
            if not deleted:
                return {
                    "found": True,
                    "already_resolved": False,
                    "approval_id": clean_approval_id,
                    "action_type": action_type,
                    "status": "approved",
                    "product_id": product_id,
                    "committed": False,
                    "reply_text": f"【{label}】已不在你的护肤柜中，无需重复移出。",
                    "card": None,
                }
            return {
                "found": True,
                "already_resolved": False,
                "approval_id": clean_approval_id,
                "action_type": action_type,
                "status": "approved",
                "product_id": product_id,
                "committed": True,
                "reply_text": f"已经帮你把【{label}】从护肤柜移出啦，后续护理方案会按柜里剩下的产品来搭配。",
                "card": info_card(
                    card_id=f"{clean_approval_id}:done",
                    source_kind="skincare_cabinet",
                    title="已移出护肤柜",
                    body=f"【{label}】已从护肤柜移出。",
                ),
            }

        if action_type == CABINET_HITL_ACTION_REPLACE:
            old_pid = str(payload.get("old_product_id") or "").strip()
            old_label = str(payload.get("old_product_name") or old_pid or "原产品")
            new_brand = str(payload.get("new_brand") or "").strip()
            new_name = str(payload.get("new_product_name") or "").strip()
            new_label = str(payload.get("new_label") or f"{new_brand} {new_name}".strip() or new_name)
            spec = str(payload.get("spec") or "").strip()
            category = str(payload.get("category") or "护肤品").strip() or "护肤品"
            replaced = await cabinet_service.replace_product(
                user_id=clean_user_id,
                old_product_id=old_pid,
                brand=new_brand,
                product_name=new_name,
                spec=spec,
                category=category,
            )
            return {
                "found": True,
                "already_resolved": False,
                "approval_id": clean_approval_id,
                "action_type": action_type,
                "status": "approved",
                "old_product_id": old_pid,
                "new_product": replaced or {},
                "committed": True,
                "reply_text": f"已经帮你把护肤柜里的【{old_label}】替换为【{new_label}】啦，后续会按新产品为你搭配护理方案。",
                "card": info_card(
                    card_id=f"{clean_approval_id}:done",
                    source_kind="skincare_cabinet",
                    title="已替换护肤柜产品",
                    body=f"【{old_label}】已替换为【{new_label}】。",
                ),
            }

        await _rollback_pending_ticket(db, clean_approval_id, clean_user_id)
        raise ValueError(f"不支持的护肤柜审批动作类型: {action_type}")
    except Exception:
        await _rollback_pending_ticket(db, clean_approval_id, clean_user_id)
        raise

