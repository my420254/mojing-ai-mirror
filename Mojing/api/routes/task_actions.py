"""供 Go Backend 调用的受鉴权任务操作接口；严格拒绝信任客户端提交的原始任务载荷。"""

from __future__ import annotations

import hmac
import os
import shutil
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from loguru import logger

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
    from Mojing.api.request_link import has_valid_internal_gateway_auth

    if not has_valid_internal_gateway_auth(request):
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


def _escape_redis_glob(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("*", "\\*")
        .replace("?", "\\?")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


async def _wipe_agent_redis_keys_for_tenant(
    tenant_key: str, *, redis_client: Any | None = None
) -> int:
    clean_tenant = str(tenant_key or "").strip()
    if not clean_tenant:
        return 0
    owned_client = False
    client = redis_client
    if client is None:
        redis_url = (
            os.getenv("RUNTIME_TASK_REDIS_URL", "").strip()
            or os.getenv("REDIS_URL", "").strip()
        )
        if redis_url:
            import redis.asyncio as aioredis

            client = aioredis.from_url(
                redis_url,
                decode_responses=True,
                socket_timeout=3.0,
                socket_connect_timeout=3.0,
            )
            owned_client = True
    if client is None:
        return 0

    escaped = _escape_redis_glob(clean_tenant)
    patterns = (
        f"*:{escaped}",
        f"*:{escaped}:*",
        f"{escaped}:*",
        escaped,
    )
    matched_keys: set[str] = set()
    try:
        for pattern in patterns:
            async for key in client.scan_iter(match=pattern, count=200):
                matched_keys.add(str(key))
        if not matched_keys:
            return 0
        deleted_total = 0
        keys_list = sorted(matched_keys)
        for i in range(0, len(keys_list), 200):
            chunk = keys_list[i : i + 200]
            deleted_total += int(await client.delete(*chunk) or 0)
        return deleted_total
    finally:
        if owned_client and hasattr(client, "aclose"):
            try:
                await client.aclose()
            except Exception as exc:
                logger.debug("privacy_wipe redis close note: {}", exc)


@router.post("/internal/agent/privacy/wipe")
async def wipe_user_privacy_data(request: Request) -> dict[str, Any]:
    """账号注销一键隐私清零（G-SEC-03）：同步销毁 Agent 侧该用户全部向量块、记忆/百科、媒体引用、本地文件与缓存。"""
    import re
    from pathlib import Path

    from Mojing.api.request_link import mask_identifier

    _require_service_auth(request)
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "PRIVACY_WIPE_INVALID") from exc
    if not isinstance(body, dict):
        raise HTTPException(400, "PRIVACY_WIPE_INVALID")

    tenant_key = str(body.get("tenant_key") or body.get("user_id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tenant_key):
        raise HTTPException(400, "TENANT_KEY_REQUIRED")

    container = getattr(request.app.state, "container", None)
    db = getattr(container, "db", None) if container is not None else None

    from Mojing.api.routes import personal_docs as personal_docs_mod

    rag_store = getattr(request.app.state, "personal_rag_store", None)
    deleted_rag_chunks = 0
    if rag_store is not None:
        deleted_rag_chunks = int(
            await rag_store.delete_tenant_data(tenant_key=tenant_key) or 0
        )

    ingest_worker = getattr(request.app.state, "ingest_worker", None)
    if ingest_worker is not None and hasattr(ingest_worker, "purge_tenant"):
        ingest_worker.purge_tenant(tenant_key)

    upload_dir = getattr(personal_docs_mod, "_UPLOAD_DIR", None)
    removed_upload_dir = False
    if upload_dir is not None:
        base_resolved = Path(upload_dir).resolve()
        tenant_upload_dir = (base_resolved / tenant_key).resolve()
        if not tenant_upload_dir.is_relative_to(base_resolved) or tenant_upload_dir == base_resolved:
            raise HTTPException(400, "TENANT_KEY_REQUIRED")
        if tenant_upload_dir.exists():
            try:
                shutil.rmtree(tenant_upload_dir)
                removed_upload_dir = True
            except FileNotFoundError:
                removed_upload_dir = False
            except OSError as exc:
                raise HTTPException(500, f"UPLOAD_WIPE_FAILED: {type(exc).__name__}") from exc

    if db is not None and hasattr(db, "acquire"):
        async with db.acquire() as conn:
            async with conn.transaction():
                for candidate_table, col_expr in (
                    ("agent.personal_rag_chunks", "tenant_key = $1"),
                    ("agent.agent_document_block_meta", "user_id = $1"),
                ):
                    reg = await conn.fetchval("SELECT to_regclass($1)", candidate_table)
                    if reg is not None:
                        res_tag = await conn.execute(
                            f"DELETE FROM {candidate_table} WHERE {col_expr}",
                            tenant_key,
                        )
                        if candidate_table == "agent.personal_rag_chunks" and deleted_rag_chunks == 0:
                            try:
                                deleted_rag_chunks = int(str(res_tag or "").split()[-1])
                            except (ValueError, IndexError):
                                deleted_rag_chunks = 0
                await conn.execute(
                    "DELETE FROM agent.agent_document_versions WHERE tenant_key = $1 OR user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_documents WHERE tenant_key = $1 OR user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_media_assets WHERE tenant_key = $1 OR user_id = $1 OR owner_user_id::text = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_memory_entries WHERE tenant_key = $1 OR user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_memory_ledgers WHERE tenant_key = $1 OR user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_messages WHERE tenant_key = $1 OR user_id = $1 OR owner_user_id::text = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_sessions WHERE tenant_key = $1 OR user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_obligations WHERE tenant_key = $1 OR user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_completion_events WHERE tenant_key = $1 OR user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_tool_invocations WHERE tenant_key = $1 OR user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_runtime_task_events WHERE user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_runtime_tasks WHERE tenant_key = $1 OR user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_subagent_artifacts WHERE user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_subagent_runs WHERE user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_cron_jobs WHERE user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_action_usage WHERE user_id = $1",
                    tenant_key,
                )
                await conn.execute(
                    "DELETE FROM agent.agent_user_state WHERE tenant_key = $1 OR user_id = $1",
                    tenant_key,
                )
                # 兼容后续安全本体表与前缀缓存表（若已存在则一并清空，严禁运行时建表）
                for candidate_table, col_expr in (
                    ("agent.user_safety_ontology", "tenant_key = $1 OR user_id = $1"),
                    ("agent.safety_ontology_records", "tenant_key = $1 OR user_id = $1"),
                    ("agent.agent_llm_prefix_caches", "tenant_key = $1"),
                ):
                    reg = await conn.fetchval("SELECT to_regclass($1)", candidate_table)
                    if reg is not None:
                        await conn.execute(
                            f"DELETE FROM {candidate_table} WHERE {col_expr}",
                            tenant_key,
                        )

    sessions_store = getattr(container, "sessions", None) if container is not None else None
    if sessions_store is not None and hasattr(sessions_store, "clear_tenant_sessions"):
        sessions_store.clear_tenant_sessions(tenant_key)

    subagent_store = getattr(container, "subagent_store", None) if container is not None else None
    if subagent_store is not None and hasattr(subagent_store, "clear_tenant_sessions"):
        subagent_store.clear_tenant_sessions(tenant_key)

    tool_cache = getattr(container, "tool_cache", None) if container is not None else None
    if tool_cache is not None and hasattr(tool_cache, "invalidate"):
        await tool_cache.invalidate(f"*:{_escape_redis_glob(tenant_key)}*")

    redis_client = getattr(container, "redis_client", None) if container is not None else None
    try:
        if redis_client is not None:
            deleted_redis = await _wipe_agent_redis_keys_for_tenant(
                tenant_key, redis_client=redis_client
            )
        else:
            deleted_redis = await _wipe_agent_redis_keys_for_tenant(tenant_key)
    except Exception as exc:
        logger.warning(
            "privacy_wipe redis error tenant={} err={}",
            mask_identifier(tenant_key),
            exc,
        )
        raise HTTPException(503, f"REDIS_WIPE_FAILED: {type(exc).__name__}") from exc

    logger.info(
        "AUDIT privacy_wipe completed tenant={} rag_chunks={} redis_keys={} removed_upload_dir={}",
        mask_identifier(tenant_key),
        deleted_rag_chunks,
        deleted_redis,
        removed_upload_dir,
    )
    return {
        "ok": True,
        "tenant_key": tenant_key,
        "deleted_rag_chunks": deleted_rag_chunks,
        "deleted_redis_keys": deleted_redis,
        "removed_upload_dir": removed_upload_dir,
    }
