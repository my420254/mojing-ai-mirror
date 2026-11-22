"""面向护肤柜写入与覆盖变更的 LangGraph 人工审批（HITL）工作流。

基于 LangGraph 原生 ``interrupt()`` 挂起原语与 ``Command(resume=...)`` 恢复机制，
底层持久化依托 ``AsyncPostgresSaver`` 检查点以及 ``backend.hitl_approvals`` / ``backend.skincare_cabinet_products``。
"""

from __future__ import annotations

import json
import uuid
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph
from langgraph.types import Command, interrupt

from Mojing.subagent.checkpointer import create_checkpointer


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


def build_cabinet_hitl_graph(*, db: Any | None = None, checkpointer: Any | None = None):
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
    """启动护肤柜 HITL 审批状态图，并在 ``interrupt()`` 节点挂起等待用户二次确认。"""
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
) -> dict[str, Any]:
    """通过 ``Command(resume=...)`` 恢复已挂起的护肤柜审批图，执行最终入库提交或拒绝回退。"""
    saver, pool = await create_checkpointer()
    try:
        app = build_cabinet_hitl_graph(db=db, checkpointer=saver)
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
