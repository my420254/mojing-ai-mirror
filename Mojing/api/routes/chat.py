"""Chat 路由：/agent/ingress 与 /agent/history"""

from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from loguru import logger

from Mojing.api.ingress_delivery import (
    submit_mojing_user_ingress,
    submit_openai_compatible_user_ingress,
)
from Mojing.api.request_link import attach_http_request_link
from Mojing.api.request_utils import resolve_agent_ingress_context
from Mojing.api.schemas import (
    AgentIngressPayload,
    SessionBoundaryPayload,
    make_error_payload,
)
from Mojing.api.session_ingress import MainSessionIngressCoordinator

router = APIRouter()

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


def _get_container(request: Request):
    return request.app.state.container


def _get_main_session_ingress(c) -> MainSessionIngressCoordinator:
    coordinator = getattr(c, "main_session_ingress", None)
    if coordinator is None:
        raise RuntimeError("main_session_ingress is not initialized")
    return coordinator


# ---------------------------------------------------------------------------
# 副作用：用户上传图片时只记录资产，不自动派发分析任务
# ---------------------------------------------------------------------------


async def _record_uploaded_images(
    c,
    *,
    tenant_key: str,
    session_key: str,
    origin_session_key: str | None = None,
    media: list[str],
    message_id: str | None,
    query: str,
    owner_user_id: str | None = None,
    binding_id: str | None = None,
) -> None:
    del origin_session_key, query
    if not media or c.image_repo is None:
        return
    for image_ref in media:
        if not isinstance(image_ref, str) or not image_ref.strip():
            continue
        try:
            await c.image_repo.create_job(
                tenant_key=tenant_key,
                session_key=session_key,
                image_ref=image_ref,
                message_id=message_id,
                status="uploaded",
                owner_user_id=owner_user_id,
                binding_id=binding_id,
            )
        except Exception as exc:
            logger.warning("image_repo.create_job 失败：{}", exc)
            continue


async def _register_backend_delivery_route(c, ctx: dict) -> None:
    if not str(ctx.get("session_key") or "").startswith("main:"):
        return
    external_user_id = str(ctx.get("external_user_id") or "").strip()
    external_session_id = str(ctx.get("external_session_id") or "").strip()
    if not external_user_id or not external_session_id:
        return
    delivery = getattr(c, "delivery", None)
    if delivery is None:
        return
    try:
        await delivery.activation_service.register_backend_route(
            tenant_key=ctx["tenant_key"],
            internal_session_key=ctx["session_key"],
            external_user_id=external_user_id,
            external_session_id=external_session_id,
        )
    except Exception as exc:
        # 路由刷新属于后台非关键动作，绝不能阻塞用户的正常 SSE 对话响应流。
        logger.warning(
            "Backend delivery route registration failed: tenant={} session={} err={}",
            ctx.get("tenant_key"),
            ctx.get("session_key"),
            exc,
        )


# ---------------------------------------------------------------------------
# 对话与会话管理路由定义
# ---------------------------------------------------------------------------


@router.post("/agent/ingress", response_model=None)
async def agent_ingress(request: Request) -> StreamingResponse | JSONResponse:
    """Mojing Agent 统一对话入口路由(''POST /agent/ingress'')。

    当前 V0.1 契约支持两类输入事件：
      - ''user_message''：小程序/硬件端实时用户输入，通过 SSE 流式返回回复与卡片事件
      - ''system_activation''：后台系统主动触发唤醒，异步入队并立即返回受理回执
    """
    c = _get_container(request)
    req_trace_id = getattr(request.state, "trace_id", None)
    try:
        raw_payload = await request.json()
    except Exception as exc:
        logger.warning("Request body JSON parse failed: {}", exc)
        return JSONResponse(
            make_error_payload(
                "Request body must be valid JSON",
                code="INVALID_JSON",
                trace_id=req_trace_id,
            ),
            status_code=400,
        )

    if isinstance(raw_payload, dict):
        try:
            validated = AgentIngressPayload.model_validate(raw_payload)
            payload = {**raw_payload, **validated.to_raw_dict()}
        except Exception as exc:
            logger.warning("Agent ingress payload validation failed: {}", exc)
            return JSONResponse(
                make_error_payload(
                    f"Invalid request payload structure: {exc}",
                    code="VALIDATION_ERROR",
                    trace_id=req_trace_id,
                ),
                status_code=400,
            )
    else:
        payload = raw_payload

    try:
        ctx = resolve_agent_ingress_context(payload)
    except ValueError as exc:
        return JSONResponse(
            make_error_payload(
                str(exc), code="VALIDATION_ERROR", trace_id=req_trace_id
            ),
            status_code=400,
        )

    if ctx.get("message_type") == "user_message" and ctx.get("authorized_location") is None:
        import re as _re

        _msg_text = str(ctx.get("message") or "")
        if _re.search(
            r"天气|气温|温度|下雨|晴天|阴天|防晒|紫外线|uv|湿度|空气质量|穿衣|外出|出行",
            _msg_text,
            _re.IGNORECASE,
        ):
            from Mojing.services.ip_geo import resolve_ip_city_location

            meta_ip = str((ctx.get("metadata") or {}).get("client_ip") or "").strip()
            xff_ip = str(request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            xri_ip = str(request.headers.get("X-Real-IP") or "").strip()
            peer_ip = str(getattr(request.client, "host", "") or "").strip()
            client_ip = meta_ip or xff_ip or xri_ip or peer_ip
            if client_ip:
                redis_client = getattr(c, "redis_client", None) if c is not None else None
                ip_loc = await resolve_ip_city_location(client_ip, redis_client=redis_client)
                if ip_loc is not None:
                    ctx["authorized_location"] = ip_loc

    ingress = _get_main_session_ingress(c)
    if ctx["message_type"] == "system_activation":
        reminder_text = str(ctx.get("reminder_text") or "").strip()
        if not reminder_text:
            return JSONResponse(
                make_error_payload(
                    "Missing required field: reminder_text",
                    code="MISSING_FIELD",
                    trace_id=req_trace_id,
                ),
                status_code=400,
            )
        ingress_id = await ingress.submit_system_activation(
            session_key=ctx["session_key"],
            tenant_key=ctx["tenant_key"],
            activation_kind=ctx["activation_kind"],
            task_id=ctx["task_id"],
            summary=ctx["summary"],
            reminder_text=reminder_text,
            source_type=ctx["source_type"],
            source_id=ctx.get("source_id"),
            source_session_key=ctx.get("source_session_key"),
            business_ref_type=ctx.get("business_ref_type"),
            business_ref_id=ctx.get("business_ref_id"),
            priority=ctx.get("priority", "low"),
            delivery_policy=ctx.get("delivery_policy", "best_effort"),
            preempt_policy=ctx.get(
                "preempt_policy", "drop_if_session_busy_or_user_arrives"
            ),
            dedupe_key=ctx.get("dedupe_key"),
            payload_json=ctx.get("payload_json") or {},
        )
        return JSONResponse(
            {
                "ok": True,
                "message_type": "system_activation",
                "status": "queued",
                "ingress_id": ingress_id,
                "tenant_key": ctx["tenant_key"],
                "session_key": ctx["session_key"],
            }
        )

    if ctx.get("prompt_surface") == "device":
        device_id = str(ctx.get("device_id") or "").strip()
        expected_session = f"main:{device_id}" if device_id else ""
        if not device_id or ctx.get("session_key") != expected_session:
            return JSONResponse(
                make_error_payload(
                    "Invalid hardware device/session context",
                    code="INVALID_DEVICE_CONTEXT",
                    trace_id=req_trace_id,
                ),
                status_code=400,
            )
        ownership = await c.hardware_ownership_repo.resolve_active(device_id)
        if ownership is None:
            return JSONResponse(
                make_error_payload(
                    "No active user binding for hardware device",
                    code="DEVICE_UNBOUND",
                    trace_id=req_trace_id,
                ),
                status_code=409,
            )
        claimed_owners = {
            str(payload.get(k) or "").strip()
            for k in ("owner_user_id", "user_id", "tenant_key")
            if isinstance(payload, dict)
        } - {"", "__default__"}
        claimed_binding = (
            str(payload.get("binding_id") or "").strip()
            if isinstance(payload, dict)
            else ""
        )
        if (
            any(owner != ownership.owner_user_id for owner in claimed_owners)
            or (claimed_binding and claimed_binding != ownership.binding_id)
        ):
            from Mojing.api.request_link import mask_identifier

            logger.warning(
                "Rejected stale hardware ownership on /agent/ingress device_id={} claimed_owners={} claimed_binding={} active_owner={} active_binding={}",
                mask_identifier(device_id),
                [mask_identifier(o) for o in sorted(claimed_owners)],
                mask_identifier(claimed_binding),
                mask_identifier(ownership.owner_user_id),
                mask_identifier(ownership.binding_id),
            )
            return JSONResponse(
                make_error_payload(
                    "Stale hardware device ownership rejected",
                    code="DEVICE_OWNERSHIP_STALE",
                    trace_id=req_trace_id,
                ),
                status_code=409,
            )
        # 服务端绑定的身份归属具有唯一权威性，绝不允许调用方在请求体中透传的用户字段
        # 决定谁拥有硬件对话历史归属权，防止越权串号。
        ctx["tenant_key"] = ownership.owner_user_id
        ctx["owner_user_id"] = ownership.owner_user_id
        ctx["binding_id"] = ownership.binding_id

    message = ctx["message"]
    if not message and not ctx["media"]:
        return JSONResponse(
            make_error_payload(
                "Missing required field: message",
                code="MISSING_FIELD",
                trace_id=req_trace_id,
            ),
            status_code=400,
        )
    if ctx.get("delivery_mode") != "sse":
        return JSONResponse(
            make_error_payload(
                "Only delivery.mode=sse is supported for user_message in V0.1",
                code="UNSUPPORTED_DELIVERY_MODE",
                trace_id=req_trace_id,
            ),
            status_code=400,
        )

    attach_http_request_link(ctx, request)

    await _register_backend_delivery_route(c, ctx)

    await _record_uploaded_images(
        c,
        tenant_key=ctx["tenant_key"],
        session_key=ctx["session_key"],
        origin_session_key=ctx.get("origin_session_key"),
        media=ctx["media"],
        message_id=ctx.get("message_id"),
        query=message,
        owner_user_id=ctx.get("owner_user_id"),
        binding_id=ctx.get("binding_id"),
    )

    sse_headers = {
        **_SSE_HEADERS,
        "X-Mojing-Sticky-Key": f"{ctx['tenant_key']}:{ctx['session_key']}",
    }

    delivery_format = str(ctx.get("delivery_format") or "mojing")
    if ctx.get("prompt_surface") == "device" and await request.is_disconnected():
        return JSONResponse(
            {"ok": False, "error": "Hardware request was superseded"},
            status_code=499,
        )
    if delivery_format == "openai_compatible":
        return await submit_openai_compatible_user_ingress(
            ingress,
            ctx,
            sse_headers=sse_headers,
        )
    if delivery_format not in {"mojing", "mojing_sse"}:
        return JSONResponse(
            {"ok": False, "error": f"Unsupported delivery.format: {delivery_format}"},
            status_code=400,
        )
    return await submit_mojing_user_ingress(
        ingress,
        ctx,
        sse_headers=sse_headers,
    )


async def _fetch_session_messages_history(
    c,
    session_id: str,
    limit: int = 50,
    *,
    tenant_key: str | None = None,
) -> list[dict]:
    db = getattr(c, "agent_pg_db", None) or getattr(
        getattr(c, "session_repo", None), "_db", None
    )
    if db is None:
        return []

    clean_id = str(session_id or "local_main_session").strip()
    if clean_id.startswith("main:"):
        k1 = clean_id
        k2 = clean_id.removeprefix("main:")
    else:
        k1 = f"main:{clean_id}"
        k2 = clean_id

    clean_tenant = str(tenant_key or "").strip()
    if not clean_tenant:
        return []

    try:
        async with db.acquire_readonly(tenant_key=clean_tenant) as conn:
            rows = await conn.fetch(
                """
                SELECT message_id, seq, role, message_type, text_content, message_json, created_at
                FROM (
                    SELECT message_id, seq, role, message_type, text_content, message_json, created_at
                    FROM agent.agent_messages
                    WHERE session_id IN ($1, $2)
                      AND role IN ('user', 'assistant')
                      AND (tenant_key = $4 OR owner_user_id::text = $4 OR user_id = $4)
                      AND deleted = false
                    ORDER BY seq DESC, created_at DESC
                    LIMIT $3
                ) sub
                ORDER BY seq ASC, created_at ASC
                """,
                k1,
                k2,
                limit,
                clean_tenant,
            )
            items = []
            for r in rows:
                role = r["role"]
                sender_type = "user" if role == "user" else "assistant"
                content = (r["text_content"] or "").strip()
                image_url = ""
                message_type = r["message_type"] or "text"

                raw_json = r["message_json"]
                if raw_json:
                    try:
                        msg_data = (
                            json.loads(raw_json)
                            if isinstance(raw_json, str)
                            else raw_json
                        )
                        if isinstance(msg_data, dict):
                            c_val = msg_data.get("content")
                            if isinstance(c_val, list):
                                for part in c_val:
                                    if isinstance(part, dict):
                                        if part.get("type") == "image_url":
                                            img_info = part.get("image_url", {})
                                            image_url = img_info.get("url", "")
                                            message_type = "image"
                                        elif part.get("type") == "text" and not content:
                                            content = part.get("text", "").strip()
                            elif isinstance(c_val, str) and not content:
                                content = c_val.strip()
                    except Exception as exc:
                        logger.debug("Failed to extract message content part: {}", exc)

                if not content and image_url:
                    content = "[图片]"
                if not content and not image_url:
                    continue

                created_iso = r["created_at"].isoformat() if r["created_at"] else ""
                items.append(
                    {
                        "messageId": r["message_id"] or f"msg-{len(items)}",
                        "senderType": sender_type,
                        "messageType": message_type,
                        "content": content,
                        "imageUrl": image_url,
                        "sendTime": created_iso,
                    }
                )
            return items
    except Exception as exc:
        logger.warning("Failed to fetch session messages history: {}", exc)
        return []


@router.get("/agent/history", response_model=None)
async def get_agent_history(
    request: Request,
    session_id: str = "local_main_session",
    session_key: str | None = None,
    tenant_key: str | None = None,
    limit: int = 50,
) -> JSONResponse:
    """从 PostgreSQL 读取指定会话已落盘的 user/assistant 历史消息列表。"""
    sid = session_key or session_id
    tk = tenant_key or request.headers.get("X-Tenant-Key")
    items = await _fetch_session_messages_history(
        _get_container(request), sid, limit, tenant_key=tk
    )
    return JSONResponse(
        {
            "code": 0,
            "data": {
                "total": len(items),
                "list": items,
            },
        }
    )


@router.get("/mojing/chat/sessions/{session_id}/messages", response_model=None)
async def get_mojing_session_messages(
    request: Request,
    session_id: str,
    tenant_key: str | None = None,
    limit: int = 50,
) -> JSONResponse:
    """与前端 Backend 历史消息契约保持兼容的会话历史查询路由。"""
    tk = tenant_key or request.headers.get("X-Tenant-Key")
    items = await _fetch_session_messages_history(
        _get_container(request), session_id, limit, tenant_key=tk
    )
    return JSONResponse(
        {
            "code": 0,
            "data": {
                "total": len(items),
                "list": items,
            },
        }
    )


async def _has_session_owner_mismatch(
    c: Any, candidate_keys: set[str], caller_tenant: str
) -> bool:
    clean_caller = str(caller_tenant or "").strip()
    if not clean_caller or clean_caller in {"local_user", "__default__"}:
        return False
    sessions_store = getattr(c, "sessions", None)
    if sessions_store is not None:
        tenant_map = getattr(sessions_store, "_session_tenants", {}) or {}
        session_map = getattr(sessions_store, "_sessions", {}) or {}
        for sk in candidate_keys:
            owner = str(tenant_map.get(sk) or "").strip()
            if not owner:
                loop = session_map.get(sk)
                owner = str(getattr(loop, "tenant_key", "") or "").strip()
            if owner and owner not in {"local_user", "__default__"} and owner != clean_caller:
                return True
    db = getattr(c, "agent_pg_db", None) or getattr(
        getattr(c, "session_repo", None), "_db", None
    )
    if db is not None and hasattr(db, "acquire_readonly"):
        async with db.acquire_readonly() as conn:
            rows = await conn.fetch(
                """
                SELECT DISTINCT tenant_key
                FROM agent.agent_sessions
                WHERE session_id = ANY($1::text[])
                  AND deleted = false
                """,
                sorted(candidate_keys),
            )
        for row in rows:
            owner = str(row["tenant_key"] or "").strip()
            if owner and owner not in {"local_user", "__default__"} and owner != clean_caller:
                return True
    return False


@router.post("/agent/sessions/{session_id}/boundary", response_model=None)
async def record_session_boundary(
    request: Request,
    session_id: str,
) -> JSONResponse:
    """在现有会话中记录上下文截断边界(推进 last_consolidated_seq)。

    保证：
    1. 历史记录在 Postgres agent.agent_messages 中 100% 留存，上滑随时可查；
    2. 仅清空下一轮送进大模型 Prompt 的短期闲聊上下文；
    3. 硬件魔镜会话 (main:{设备ID}) 绝对不受影响；
    4. 长期事实、肤质画像、护肤柜与正在执行的 Kafka 异步任务完全隔离，纹丝不动。
    """
    c = _get_container(request)
    parsed_boundary = SessionBoundaryPayload()
    try:
        raw_body = await request.json()
        if isinstance(raw_body, dict):
            parsed_boundary = SessionBoundaryPayload.model_validate(raw_body)
    except Exception as exc:
        logger.debug("Session boundary body parse or validation note: {}", exc)

    target_session = (
        session_id
        or parsed_boundary.session_id
        or parsed_boundary.session_key
        or "local_main_session"
    )
    clean_id = str(target_session).strip()
    k1 = clean_id if clean_id.startswith("main:") else f"main:{clean_id}"
    k2 = clean_id.removeprefix("main:")
    tenant_key = str(
        parsed_boundary.tenant_key
        or request.headers.get("X-Tenant-Key")
        or "local_user"
    ).strip()

    if await _has_session_owner_mismatch(c, {clean_id, k1, k2}, tenant_key):
        return JSONResponse(
            make_error_payload(
                "Session belongs to another tenant",
                code="SESSION_OWNERSHIP_FORBIDDEN",
                trace_id=str(request.headers.get("X-Trace-Id") or ""),
            ),
            status_code=403,
        )

    db = getattr(c, "agent_pg_db", None) or getattr(
        getattr(c, "session_repo", None), "_db", None
    )
    boundary_seq = 0
    if db is not None:
        try:
            async with db.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    SELECT COALESCE(MAX(seq) + 1, 0) AS next_seq
                    FROM agent.agent_messages
                    WHERE session_id IN ($1, $2)
                      AND deleted = false
                    """,
                    k1,
                    k2,
                )
                boundary_seq = int(row["next_seq"] or 0)
                # 同时对原 key (手机会话 clean_id) 与规范化 key (main:clean_id) 记录边界指针
                # 确保无论下游以何种前缀重新加载会话，last_consolidated_seq 均能生效！
                for target_key in {clean_id, k1}:
                    await conn.execute(
                        """
                        INSERT INTO agent.agent_sessions
                            (session_id, user_id, tenant_key, session_type, is_primary,
                             last_consolidated_seq, created_at, updated_at, deleted)
                        VALUES ($1, $2, $2, 'main', true, $3, now(), now(), false)
                        ON CONFLICT (session_id) DO UPDATE SET
                            last_consolidated_seq = EXCLUDED.last_consolidated_seq,
                            updated_at = now(),
                            deleted = false
                        """,
                        target_key,
                        tenant_key,
                        boundary_seq,
                    )
        except Exception as exc:
            logger.warning("record_session_boundary db error: {}", exc)
            return JSONResponse(
                {
                    "code": -1,
                    "ok": False,
                    "session_id": clean_id,
                    "error": f"record_session_boundary_failed: {type(exc).__name__}: {exc}",
                },
                status_code=500,
            )

    # 清空内存中当前会话的临时工作区 loop.messages
    sessions_store = getattr(c, "sessions", None)
    if sessions_store is not None:
        for key in {clean_id, k1, k2}:
            loop = getattr(sessions_store, "_sessions", {}).get(key)
            if loop is not None:
                loop.history_offset = loop.absolute_message_count
                loop.messages.clear()
                loop.consolidated_from = 0
                logger.info(
                    "Session {} in-memory loop messages cleared to boundary seq {}",
                    key,
                    boundary_seq,
                )

    return JSONResponse(
        {
            "code": 0,
            "ok": True,
            "session_id": clean_id,
            "boundary_seq": boundary_seq,
            "message": "已成功记录上下文截断边界，上一轮对话已收拢归档",
        }
    )


@router.post("/chat/sessions/{session_id}/abort")
@router.post("/agent/sessions/{session_id}/abort")
async def abort_session(session_id: str, request: Request) -> JSONResponse:
    """通过 Redis 发布订阅信号触发跨实例(跨 Pod)的活跃流式生成中断。"""
    c = _get_container(request)
    session_guard = getattr(c, "session_guard", None)
    clean_id = (
        session_id.removeprefix("main:")
        .removeprefix("skin_diary:")
        .removeprefix("deep_report:")
    )
    candidate_keys = {
        session_id,
        clean_id,
        f"main:{clean_id}",
        f"skin_diary:{clean_id}",
        f"deep_report:{clean_id}",
    }
    caller_tenant = str(request.headers.get("X-Tenant-Key") or "").strip()
    if caller_tenant and await _has_session_owner_mismatch(
        c, candidate_keys, caller_tenant
    ):
        return JSONResponse(
            make_error_payload(
                "Session belongs to another tenant",
                code="SESSION_OWNERSHIP_FORBIDDEN",
                trace_id=str(request.headers.get("X-Trace-Id") or ""),
            ),
            status_code=403,
        )

    # 1. 跨 Pod 广播：写入 Redis abort 标志，主会话与子会话(skin_diary/deep_report)在当前 Pod 或任意 Pod 立刻检测并中断
    if session_guard is not None:
        for sk in candidate_keys:
            await session_guard.trigger_abort(sk)

    # 2. 本地内存中断：若当前进程正承载该主会话或子会话，直接中断其 ReactLoop 与 interrupt_event
    sessions_store = getattr(c, "sessions", None)
    if sessions_store is not None:
        for sk in candidate_keys:
            loop = getattr(sessions_store, "_sessions", {}).get(sk)
            if loop is not None and hasattr(loop, "interrupt"):
                loop.interrupt()

    subagent_store = getattr(c, "subagent_store", None)
    if subagent_store is not None and hasattr(subagent_store, "interrupt"):
        for sk in candidate_keys:
            subagent_store.interrupt(sk)

    logger.info(
        "Session abort triggered across cluster for session_id={} keys={}",
        session_id,
        sorted(candidate_keys),
    )
    return JSONResponse(
        {
            "code": 0,
            "ok": True,
            "session_id": session_id,
            "message": "已成功向集群下发流式打断信号",
        }
    )
