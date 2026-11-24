"""供 Go Backend 调用的受鉴权任务操作接口；严格拒绝信任客户端提交的原始任务载荷。"""

from __future__ import annotations

import hmac
import os
import uuid

from fastapi import APIRouter, HTTPException, Request

router = APIRouter()
STREAMS = {
    "deep_research": "deep_research",
    "skin_diary_generation": "skin_diary",
    "cabinet_product_research": "cabinet_product",
    "image_analysis": "skin_analysis",
}


async def perform_task_action(
    container, *, tenant_key, task_id, action, idempotency_key
):
    repo = container.runtime_task_repo
    # 对同一原始任务跨 Agent 进程串行化操作，防止并发状态翻转与重复派发。
    async with container.db.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext($1))",
                f"task-action:{tenant_key}:{task_id}",
            )
            original = await repo.get(task_id)
            if original is None or original.tenant_key != tenant_key:
                raise HTTPException(404, "TASK_NOT_FOUND")
            if original.task_type not in STREAMS:
                raise HTTPException(409, "TASK_ACTION_UNSUPPORTED")
            if action == "cancel":
                if original.status == "succeeded":
                    raise HTTPException(409, "TASK_ALREADY_COMPLETED")
                if original.status not in {"cancelled", "failed"}:
                    await repo.mark_cancelled(task_id, summary="用户取消了任务")
                return {
                    "task_id": task_id,
                    "status": "cancelled" if original.status != "failed" else "failed",
                }
            if action != "retry" or original.status not in {"failed", "cancelled"}:
                raise HTTPException(409, "TASK_NOT_RETRYABLE")
            retry_id = uuid.uuid5(
                uuid.NAMESPACE_URL, f"mojing:{tenant_key}:{task_id}:{idempotency_key}"
            ).hex
            existing = await repo.get(retry_id)
            enqueue_failed = (
                existing is not None
                and existing.status == "failed"
                and getattr(existing, "summary", None) == "runtime task enqueue failed"
                and not getattr(existing, "queue_message_id", None)
            )
            if existing is not None and not enqueue_failed:
                return {"task_id": retry_id, "status": existing.status, "replay": True}
            task = await repo.get_retry_envelope(task_id)
            if task is None or task.tenant_key != tenant_key:
                raise HTTPException(404, "TASK_NOT_FOUND")
            payload = dict(task.payload or {})
            try:
                current_attempt = int(payload.get("auto_retry_attempt") or 1)
            except (TypeError, ValueError):
                current_attempt = 1
            payload["auto_retry_attempt"] = max(1, current_attempt) + 1
            task.payload = payload
            task.task_id = retry_id
            await container.runtime.submit_task(
                task, tool_name=original.tool_name, summary="用户重试任务"
            )
            return {"task_id": retry_id, "status": "queued", "replay": False}


def _require_service_auth(request: Request) -> None:
    from Mojing.config import make_backend_agent_projection_token

    token = make_backend_agent_projection_token()
    supplied = request.headers.get("authorization", "")
    if not token or not hmac.compare_digest(supplied, f"Bearer {token}"):
        raise HTTPException(401, "SERVICE_AUTH_INVALID")


@router.post("/internal/tasks/{task_id}/{action}")
async def task_action(task_id: str, action: str, request: Request):
    _require_service_auth(request)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "TASK_ACTION_INVALID")
    if not isinstance(body, dict):
        raise HTTPException(400, "TASK_ACTION_INVALID")
    tenant = str(body.get("user_id") or "").strip()
    key = str(body.get("idempotency_key") or "").strip()
    if not tenant or not key or len(key) > 200 or action not in {"retry", "cancel"}:
        raise HTTPException(400, "TASK_ACTION_INVALID")
    return await perform_task_action(
        request.app.state.container,
        tenant_key=tenant,
        task_id=task_id,
        action=action,
        idempotency_key=key,
    )


@router.post("/internal/agent/journey/event")
async def post_journey_event_route(request: Request):
    """接收来自 mojing-backend 的用户旅程里程碑事件，并推进对应租户的阶段状态。"""
    _require_service_auth(request)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "JOURNEY_EVENT_INVALID")
    if not isinstance(body, dict):
        raise HTTPException(400, "JOURNEY_EVENT_INVALID")
    tenant = str(body.get("user_id") or "").strip()
    event = str(body.get("event") or "").strip()
    if not tenant or not event or len(event) > 128:
        raise HTTPException(400, "JOURNEY_EVENT_INVALID")

    container = request.app.state.container
    repo = getattr(container, "tenant_state_repo", None)
    if repo is None:
        raise HTTPException(503, "JOURNEY_SERVICE_UNAVAILABLE")

    from Mojing.journey.progression import JourneyProgressionService

    service = JourneyProgressionService(
        tenant_state_repo=repo,
        sessions=getattr(container, "sessions", None),
    )
    outcome = await service.record_event(tenant, event)
    if outcome is None:
        stage = await repo.get_stage(tenant)
        return {
            "event": event,
            "stage_before": stage,
            "stage_after": stage,
            "promoted": False,
        }
    return {
        "event": outcome.event,
        "stage_before": outcome.stage_before,
        "stage_after": outcome.stage_after,
        "promoted": bool(outcome.promoted),
    }


@router.post("/agent/hitl/cabinet/request")
async def request_cabinet_hitl(request: Request):
    _require_service_auth(request)
    body = await request.json()
    tenant = str(body.get("tenant_key") or body.get("user_id") or "").strip()
    if not tenant:
        raise HTTPException(400, "TENANT_KEY_REQUIRED")
    from Mojing.subagent.cabinet_hitl import request_cabinet_write_hitl

    container = request.app.state.container
    return await request_cabinet_write_hitl(
        user_id=tenant,
        brand=str(body.get("brand") or ""),
        product_name=str(body.get("product_name") or ""),
        category=str(body.get("category") or "护肤"),
        spec=str(body.get("spec") or ""),
        core_ingredients=list(body.get("core_ingredients") or []),
        efficacy_tags=list(body.get("efficacy_tags") or []),
        db=container.db,
    )


@router.get("/agent/hitl/approvals")
async def list_hitl_approvals(request: Request, tenant_key: str):
    _require_service_auth(request)
    container = request.app.state.container
    async with container.db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT approval_id, action_type, summary, payload_json, status, decision_note, created_at, resolved_at
            FROM backend.hitl_approvals
            WHERE user_id = $1::uuid
            ORDER BY created_at DESC
            LIMIT 20
            """,
            tenant_key,
        )
    return {
        "approvals": [
            {
                "approval_id": r["approval_id"],
                "action_type": r["action_type"],
                "summary": r["summary"],
                "payload": r["payload_json"],
                "status": r["status"],
                "decision_note": r["decision_note"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else "",
                "resolved_at": r["resolved_at"].isoformat() if r["resolved_at"] else "",
            }
            for r in rows
        ]
    }


@router.post("/agent/hitl/approvals/{approval_id}/decide")
async def decide_hitl_approval(approval_id: str, request: Request):
    _require_service_auth(request)
    body = await request.json()
    tenant = str(body.get("tenant_key") or body.get("user_id") or "").strip()
    approved = bool(body.get("approved", False))
    note = str(body.get("decision_note") or body.get("note") or "")
    container = request.app.state.container
    async with container.db.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT user_id::text AS user_id, status, action_type FROM backend.hitl_approvals WHERE approval_id = $1",
            approval_id,
        )
    if not row or (tenant and row["user_id"] != tenant):
        raise HTTPException(404, "APPROVAL_NOT_FOUND")
    if row["status"] != "pending":
        return {
            "approval_id": approval_id,
            "status": row["status"],
            "already_resolved": True,
        }

    from Mojing.subagent.cabinet_hitl import (
        CABINET_HITL_ACTION_DELETE,
        CABINET_HITL_ACTION_REPLACE,
        resolve_cabinet_hitl_action,
        resume_cabinet_write_hitl,
    )

    action_type = str(row["action_type"] or "")
    if action_type in {CABINET_HITL_ACTION_DELETE, CABINET_HITL_ACTION_REPLACE}:
        cabinet_service = getattr(container, "skincare_cabinet_repo", None) or getattr(
            container, "skincare_cabinet_service", None
        )
        return await resolve_cabinet_hitl_action(
            db=container.db,
            cabinet_service=cabinet_service,
            approval_id=approval_id,
            user_id=str(row["user_id"]),
            approved=approved,
            decision_note=note,
        )

    return await resume_cabinet_write_hitl(
        approval_id=approval_id,
        approved=approved,
        decision_note=note,
        db=container.db,
        redis_client=getattr(container, "redis_client", None),
    )
