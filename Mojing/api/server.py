"""Mojing API Server — V3 兼容 V2 接口规范

Endpoints:
  POST /agent/ingress       — 统一 Agent ingress，支持 app / device / system_activation
  GET  /admin               — Dev 调试页面
  GET  /health              — 健康检查
"""
from __future__ import annotations

from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from loguru import logger

from Mojing.api.composition import build_container
from Mojing.api.request_link import install_health_access_filter, parse_w3c_traceparent
from Mojing.api.routes.chat import router as chat_router
from Mojing.api.routes.health import router as health_router
from Mojing.api.routes.task_actions import router as task_actions_router
from Mojing.api.schemas import make_error_payload
from Mojing.infra.rate_limiter import Priority, make_rate_limiter
from simpleclaw.runtime.snowflake import next_uuidv7_trace_id


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    await startup()
    try:
        yield
    finally:
        await shutdown()


app = FastAPI(title="Mojing Agent V3", lifespan=_lifespan)

# Attach enterprise rate limiter instance to application state
rate_limiter = make_rate_limiter()
app.state.rate_limiter = rate_limiter


@app.middleware("http")
async def trace_header_middleware(request: Request, call_next):
    """Echo X-Trace-Id on HTTP responses for end-to-end distributed tracing observability."""
    raw_header = request.headers.get("X-Trace-Id")
    if not raw_header:
        raw_header = parse_w3c_traceparent(request.headers.get("traceparent"))
    trace_id = str(raw_header or "").strip() or next_uuidv7_trace_id()
    request.state.trace_id = trace_id

    response = await call_next(request)

    final_trace_id = getattr(request.state, "trace_id", None) or trace_id
    response.headers["X-Trace-Id"] = final_trace_id
    return response


@app.middleware("http")
async def gateway_rate_limit_middleware(request: Request, call_next):
    """Production ingress admission control: tenant token bucket + model RPM/TPM + load shedding."""
    enabled = os.getenv("AGENT_RATE_LIMIT_ENABLED", "true").strip().lower() in ("true", "1", "yes")
    if enabled and request.url.path == "/agent/ingress":
        tenant_key = request.headers.get("X-Tenant-Key")
        header_msg_type = request.headers.get("X-Message-Type")
        priority = Priority.LOW if header_msg_type == "system_activation" else Priority.NORMAL

        if not tenant_key or header_msg_type is None:
            try:
                body_bytes = await request.body()
                if body_bytes:
                    if tenant_key and b"system_activation" not in body_bytes:
                        # Fast path: X-Tenant-Key header present and not a system_activation; skip json.loads()
                        pass
                    else:
                        data = json.loads(body_bytes.decode("utf-8"))
                        if not tenant_key:
                            tenant_key = (
                                data.get("tenant_key")
                                or data.get("tenantKey")
                                or data.get("user_id")
                                or data.get("userId")
                                or data.get("device_id")
                            )
                        if data.get("message_type") == "system_activation":
                            priority = Priority.LOW
            except Exception as exc:
                logger.debug("Failed to extract tenant_key or priority from request body: {}", exc)

        tenant_key = str(tenant_key or "default").strip()
        admitted, reason = await rate_limiter.acquire_admission(tenant_key, priority=priority)
        if not admitted:
            is_rate_limit = "rate_limit" in reason or "exhausted" in reason
            status_code = 429 if is_rate_limit else 503
            err_code = "RATE_LIMIT_EXCEEDED" if is_rate_limit else "SERVICE_OVERLOADED"
            trace_id = getattr(request.state, "trace_id", None)
            return JSONResponse(
                make_error_payload(reason, code=err_code, trace_id=trace_id),
                status_code=status_code,
            )

        try:
            response = await call_next(request)
        except BaseException:
            await rate_limiter.release_admission()
            raise

        body_iterator = getattr(response, "body_iterator", None)
        if body_iterator is not None:
            async def _guarded_body_iterator():
                try:
                    async for chunk in body_iterator:
                        yield chunk
                finally:
                    await rate_limiter.release_admission()

            response.body_iterator = _guarded_body_iterator()
            return response

        await rate_limiter.release_admission()
        return response

    return await call_next(request)


app.include_router(chat_router)
app.include_router(health_router)
app.include_router(task_actions_router)


async def startup() -> None:
    install_health_access_filter()
    container = await build_container()
    app.state.container = container

    # Admin 路由需要 app 实例，故在此动态挂载（所有 repo 已就绪）
    from admin.routes import make_admin_router
    from Mojing.config import _WORKSPACE

    _subagent_prompt_dir = Path(__file__).parent.parent / "subagent"
    app.include_router(make_admin_router(
        workspace=_WORKSPACE,
        subagent_prompt=_subagent_prompt_dir,
        db=container.db,
        document_repo=container.doc_repo,
        session_repo=container.session_repo,
        tenant_state_repo=container.tenant_state_repo,
        runtime_task_repo=container.runtime_task_repo,
        llm=container.llm,
        main_agent=container.main_agent,
        skin_diary_subagent=container.skin_diary_subagent,
        deep_report_subagent=container.deep_report_subagent,
    ))
    from admin.lab.routes import make_lab_router
    app.include_router(make_lab_router())
    await container.start()
    logger.info("Admin 路由已挂载：/admin/editor /admin/scenario /admin/lab")


async def shutdown() -> None:
    container = getattr(app.state, "container", None)
    if container is None:
        return

    await container.stop()
