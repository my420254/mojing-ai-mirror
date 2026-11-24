"""面向护肤柜写入与覆盖变更的 LangGraph 人工审批(HITL)工作流。

基于 LangGraph 原生 ''interrupt()'' 挂起原语与 ''Command(resume=...)'' 恢复机制，
底层持久化依托 ''AsyncPostgresSaver'' 检查点以及 ''backend.hitl_approvals'' / ''backend.skincare_cabinet_products''。
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph
from langgraph.types import Command, interrupt

from Mojing.delivery.cards import info_card
from Mojing.infra.user_read_cache import invalidate_cached_cabinet
from Mojing.subagent.checkpointer import create_checkpointer

CABINET_HITL_ACTION_WRITE = "skincare_cabinet_write"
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
    """判断前端回传的卡片选项是否属于护肤柜破坏性操作硬审批单。

    入参说明:
        card_id: 前端功能卡唯一标识。
        option_id: 用户点击的卡片选项标识。

    返回值:
        属于护肤柜删除或替换确认卡片操作时返回 True，否则返回 False。
    """
    clean_card = str(card_id or "").strip()
    clean_option = str(option_id or "").strip()
    if clean_card.startswith(CABINET_CARD_DELETE_PREFIX):
        return clean_option in {"confirm_delete", "keep"}
    if clean_card.startswith(CABINET_CARD_REPLACE_PREFIX):
        return clean_option in {"confirm_replace", "cancel_replace"}
    return False


def parse_device_cabinet_hitl_decision(message: str) -> bool | None:
    """仅在硬件镜前语音场景下解析明确的口头审批口令。

    入参说明:
        message: 硬件语音转写后的原始用户话术。

    返回值:
        明确同意时返回 True，明确取消时返回 False，其余模糊表达一律返回 None 交由主循环处理。
    """
    normalized = _PUNCT_STRIP_RE.sub("", str(message or "").strip())
    if not normalized:
        return None
    if normalized in _DEVICE_APPROVE_PHRASES:
        return True
    if normalized in _DEVICE_REJECT_PHRASES:
        return False
    return None


def _parse_json_payload(raw: Any) -> dict[str, Any]:
    """将数据库返回的 jsonb 字段统一解析为字典。

    入参说明:
        raw: 数据库字段原始值，可能是字典或 JSON 字符串。

    返回值:
        解析后的载荷字典，格式不合法时返回空字典。
    """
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
    """在服务端数据库写入或刷新一条待审批的护肤柜破坏性操作工单。

    入参说明:
        db: PostgreSQL 异步连接池实例。
        approval_id: 审批单唯一标识，与确认卡片 card_id 保持一致。
        user_id: 当前受信租户 UUID。
        action_type: 审批动作类型，取值 skincare_cabinet_delete 或 skincare_cabinet_replace。
        summary: 面向审计展示的中文摘要。
        payload: 服务端锁定的真实执行参数，后续确认直接读取此载荷防止模型二次篡改。
    """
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
    """查询指定用户近期仍在等待确认的最新一条护肤柜删除或替换审批单。

    入参说明:
        db: PostgreSQL 异步连接池实例。
        user_id: 当前受信租户 UUID。
        max_age_minutes: 审批单有效期窗口，单位分钟，默认 15 分钟。

    返回值:
        命中待审批记录时返回包含 approval_id、action_type、summary、payload 的字典，否则返回 None。
    """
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
    """在下游业务执行失败时将已认领的审批单回滚为 pending，允许用户重试。

    入参说明:
        db: PostgreSQL 异步连接池实例。
        approval_id: 审批单唯一标识。
        user_id: 当前受信租户 UUID。
    """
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
    """服务端原子裁决护肤柜删除或替换审批单，零大模型推理直接落库。

    入参说明:
        db: PostgreSQL 异步连接池实例。
        cabinet_service: 护肤柜业务服务客户端。
        approval_id: 审批单唯一标识。
        user_id: 当前受信租户 UUID，用于强制归属校验防越权。
        approved: 用户审批结论，True 为同意执行，False 为取消保留。
        decision_note: 审批来源或备注，例如 card:confirm_delete 或 device_voice。

    返回值:
        包含 found、already_resolved、status、committed、reply_text、card 的结构化结果字典。
    """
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


class CabinetHitlState(TypedDict, total=False):
    approval_id: str
    user_id: str
    product_id: str
    brand: str
    product_name: str
    category: str
    spec: str
    core_ingredients: list[str]
    efficacy_tags: list[str]
    conflicts: list[str]
    approved: bool
    decision_note: str
    committed: bool


async def _detect_conflicts(
    db: Any | None, user_id: str, product_name: str, core_ingredients: list[str]
) -> list[str]:
    if db is None or not hasattr(db, "acquire") or not user_id:
        return []
    user_md = ""
    try:
        async with db.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT content_markdown FROM agent.agent_documents WHERE user_id = $1 AND document_name = 'USER.md' AND deleted = false LIMIT 1",
                user_id,
            )
            if row and row["content_markdown"]:
                user_md = str(row["content_markdown"])
    except Exception:
        return []

    combined = f"{product_name} {' '.join(core_ingredients)}".lower()
    conflicts: list[str] = []
    if ("酒精" in user_md or "乙醇" in user_md) and any(
        k in combined for k in ("酒精", "乙醇", "alcohol", "爽肤水")
    ):
        conflicts.append("档案提示对高浓度酒精不耐受，入柜前请确认成分温和度")
    if ("a醇" in user_md.lower() or "视黄醇" in user_md) and any(
        k in combined for k in ("a醇", "视黄醇", "retinol")
    ):
        conflicts.append("档案提示使用A醇期间易轻微脱皮，请确认是否继续加入在用清单")
    return conflicts


def build_cabinet_hitl_graph(
    *,
    db: Any | None = None,
    checkpointer: Any | None = None,
    redis_client: Any | None = None,
):
    async def node_check_and_interrupt(state: CabinetHitlState) -> dict[str, Any]:
        conflicts = await _detect_conflicts(
            db,
            state["user_id"],
            state.get("product_name") or "",
            state.get("core_ingredients") or [],
        )
        approval_id = state.get("approval_id") or f"hitl_{uuid.uuid4().hex[:12]}"
        thread_id = f"cabinet_hitl:{approval_id}"
        summary = f"申请将「{state.get('brand', '')} {state.get('product_name', '')}」写入护肤柜"
        if conflicts:
            summary += f"（冲突提示：{'；'.join(conflicts)}）"

        if db is not None and hasattr(db, "acquire"):
            async with db.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO backend.hitl_approvals (
                        approval_id, user_id, thread_id, task_id, action_type, summary, payload_json, status
                    ) VALUES ($1, $2::uuid, $3, $4, 'skincare_cabinet_write', $5, $6::jsonb, 'pending')
                    ON CONFLICT (approval_id) DO NOTHING
                    """,
                    approval_id,
                    state["user_id"],
                    thread_id,
                    approval_id,
                    summary,
                    json.dumps(
                        {
                            "product_id": state.get("product_id") or "",
                            "brand": state.get("brand") or "",
                            "product_name": state.get("product_name") or "",
                            "category": state.get("category") or "",
                            "conflicts": conflicts,
                        },
                        ensure_ascii=False,
                    ),
                )

        decision = interrupt(
            {
                "approval_id": approval_id,
                "action_type": "skincare_cabinet_write",
                "summary": summary,
                "conflicts": conflicts,
            }
        )
        approved = bool((decision or {}).get("approved", False))
        note = str((decision or {}).get("note") or "")
        return {
            "approval_id": approval_id,
            "conflicts": conflicts,
            "approved": approved,
            "decision_note": note,
        }

    async def node_commit(state: CabinetHitlState) -> dict[str, Any]:
        approval_id = state["approval_id"]
        approved = bool(state.get("approved"))
        note = str(state.get("decision_note") or "")
        product_id = state.get("product_id") or f"prod_{uuid.uuid4().hex[:10]}"

        if db is not None and hasattr(db, "acquire"):
            async with db.acquire() as conn:
                if approved:
                    await conn.execute(
                        """
                        INSERT INTO backend.skincare_cabinet_products (
                            product_id, user_id, brand, product_name, spec, category,
                            usage_status, in_cabinet, efficacy_tags_json, core_ingredients_json, payload_json
                        ) VALUES (
                            $1, $2::uuid, $3, $4, $5, $6,
                            'using', true, $7::jsonb, $8::jsonb, $9::jsonb
                        )
                        ON CONFLICT (product_id) DO UPDATE SET
                            usage_status = 'using',
                            in_cabinet = true,
                            updated_at = NOW()
                        """,
                        product_id,
                        state["user_id"],
                        state.get("brand") or "",
                        state.get("product_name") or "",
                        state.get("spec") or "",
                        state.get("category") or "护肤",
                        json.dumps(
                            state.get("efficacy_tags") or [], ensure_ascii=False
                        ),
                        json.dumps(
                            state.get("core_ingredients") or [], ensure_ascii=False
                        ),
                        json.dumps(
                            {
                                "id": product_id,
                                "brand": state.get("brand") or "",
                                "productName": state.get("product_name") or "",
                                "spec": state.get("spec") or "",
                                "category": state.get("category") or "护肤",
                                "usageStatus": "using",
                                "inCabinet": True,
                                "efficacyTags": state.get("efficacy_tags") or [],
                                "coreIngredients": state.get("core_ingredients") or [],
                            },
                            ensure_ascii=False,
                        ),
                    )
                await conn.execute(
                    """
                    UPDATE backend.hitl_approvals
                    SET status = $2,
                        decision_note = $3,
                        resolved_at = NOW()
                    WHERE approval_id = $1
                    """,
                    approval_id,
                    "approved" if approved else "rejected",
                    note,
                )
        if approved:
            await invalidate_cached_cabinet(redis_client, state["user_id"])
        return {"product_id": product_id, "committed": approved}

    graph = StateGraph(CabinetHitlState)
    graph.add_node("approve", node_check_and_interrupt)
    graph.add_node("commit", node_commit)
    graph.set_entry_point("approve")
    graph.add_edge("approve", "commit")
    graph.add_edge("commit", END)
    return graph.compile(checkpointer=checkpointer)


async def request_cabinet_write_hitl(
    *,
    user_id: str,
    brand: str,
    product_name: str,
    category: str = "护肤",
    spec: str = "",
    core_ingredients: list[str] | None = None,
    efficacy_tags: list[str] | None = None,
    db: Any | None = None,
) -> dict[str, Any]:
    """启动护肤柜 HITL 审批状态图，并在 ''interrupt()'' 节点挂起等待用户二次确认。"""
    approval_id = f"hitl_{uuid.uuid4().hex[:12]}"
    saver, pool = await create_checkpointer()
    try:
        app = build_cabinet_hitl_graph(db=db, checkpointer=saver)
        config = {"configurable": {"thread_id": f"cabinet_hitl:{approval_id}"}}
        result = await app.ainvoke(
            {
                "approval_id": approval_id,
                "user_id": user_id,
                "product_id": f"prod_{uuid.uuid4().hex[:10]}",
                "brand": brand,
                "product_name": product_name,
                "category": category,
                "spec": spec,
                "core_ingredients": list(core_ingredients or []),
                "efficacy_tags": list(efficacy_tags or []),
            },
            config=config,
        )
        interrupts = result.get("__interrupt__") if isinstance(result, dict) else None
        payload = interrupts[0].value if interrupts else {"approval_id": approval_id}
        return {
            "status": "interrupted",
            "approval_id": approval_id,
            "interrupt": payload,
        }
    finally:
        if pool is not None:
            await pool.close()


async def resume_cabinet_write_hitl(
    *,
    approval_id: str,
    approved: bool,
    decision_note: str = "",
    db: Any | None = None,
    redis_client: Any | None = None,
) -> dict[str, Any]:
    """通过 ''Command(resume=...)'' 恢复已挂起的护肤柜审批图，执行最终入库提交或拒绝回退。"""
    saver, pool = await create_checkpointer()
    try:
        app = build_cabinet_hitl_graph(
            db=db, checkpointer=saver, redis_client=redis_client
        )
        config = {"configurable": {"thread_id": f"cabinet_hitl:{approval_id}"}}
        result = await app.ainvoke(
            Command(resume={"approved": bool(approved), "note": decision_note}),
            config=config,
        )
        return {
            "status": "approved" if result.get("committed") else "rejected",
            "approval_id": approval_id,
            "product_id": result.get("product_id") or "",
            "committed": bool(result.get("committed")),
        }
    finally:
        if pool is not None:
            await pool.close()
