"""Mojing API Server — V3 兼容 V2 接口规范

Endpoints:
  POST /agent/ingress       — 统一 Agent ingress，支持 app / device / system_activation
  GET  /admin               — Dev 调试页面
  GET  /health              — 健康检查
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from loguru import logger

from Mojing.agent.semantic_router import warmup_semantic_router

from Mojing.api.composition import build_container
from Mojing.api.request_link import install_health_access_filter, parse_w3c_traceparent
from Mojing.api.routes.cabinet import router as cabinet_router
from Mojing.api.routes.chat import router as chat_router
from Mojing.api.routes.deep_report import router as deep_report_router
from Mojing.api.routes.health import router as health_router
from Mojing.api.routes.personal_docs import router as personal_docs_router
from Mojing.api.routes.task_actions import router as task_actions_router
from Mojing.api.schemas import make_error_payload
from Mojing.infra.rate_limiter import Priority, make_rate_limiter
from Mojing.runtime.snowflake import next_uuidv7_trace_id


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    await startup()
    try:
        yield
    finally:
        await shutdown()


app = FastAPI(title="Mojing Agent V3", lifespan=_lifespan)

# 将企业级三层限流器实例挂载至 FastAPI 应用状态，供全链路中间件与健康指标共享
rate_limiter = make_rate_limiter()
app.state.rate_limiter = rate_limiter


@app.middleware("http")
async def trace_header_middleware(request: Request, call_next):
    """在响应头回显 ``X-Trace-Id``，并为每个 HTTP 请求包裹 OpenTelemetry 链路追踪 Span。"""
    raw_header = request.headers.get("X-Trace-Id")
    if not raw_header:
        raw_header = parse_w3c_traceparent(request.headers.get("traceparent"))
    trace_id = str(raw_header or "").strip() or next_uuidv7_trace_id()
    request.state.trace_id = trace_id

    try:
        from opentelemetry import trace as otel_trace
        from opentelemetry.trace import SpanKind
        from opentelemetry.trace.propagation.tracecontext import (
            TraceContextTextMapPropagator,
        )

        parent_ctx = TraceContextTextMapPropagator().extract(
            carrier=dict(request.headers)
        )
        tracer = otel_trace.get_tracer("mojing.agent")
        with tracer.start_as_current_span(
            f"{request.method} {request.url.path}",
            context=parent_ctx,
            kind=SpanKind.SERVER,
            attributes={"mojing.trace_id": trace_id},
        ) as span:
            if span.get_span_context().is_valid:
                request.state.span_id = format(span.get_span_context().span_id, "016x")
            response = await call_next(request)
    except ImportError:
        response = await call_next(request)

    final_trace_id = getattr(request.state, "trace_id", None) or trace_id
    response.headers["X-Trace-Id"] = final_trace_id
    return response


@app.middleware("http")
async def gateway_rate_limit_middleware(request: Request, call_next):
    """生产环境入口准入控制中间件：串联租户令牌桶、模型 RPM/TPM 配额与过载降载保护。"""
    enabled = os.getenv("AGENT_RATE_LIMIT_ENABLED", "true").strip().lower() in (
        "true",
        "1",
        "yes",
    )
    if enabled and request.url.path == "/agent/ingress":
        tenant_key = request.headers.get("X-Tenant-Key")
        header_msg_type = request.headers.get("X-Message-Type")
        priority = (
            Priority.LOW if header_msg_type == "system_activation" else Priority.NORMAL
        )

        if not tenant_key or header_msg_type is None:
            try:
                body_bytes = await request.body()
                if body_bytes:
                    if tenant_key and b"system_activation" not in body_bytes:
                        # 快路径优化：当请求头已携带 X-Tenant-Key 且非 system_activation 时跳过整包 json.loads() 解析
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
                logger.debug(
                    "Failed to extract tenant_key or priority from request body: {}",
                    exc,
                )

        tenant_key = str(tenant_key or "default").strip()
        admitted, reason = await rate_limiter.acquire_admission(
            tenant_key, priority=priority
        )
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


app.include_router(cabinet_router)
app.include_router(chat_router)
app.include_router(deep_report_router)
app.include_router(health_router)
app.include_router(personal_docs_router)
app.include_router(task_actions_router)


async def startup() -> None:
    install_health_access_filter()
    container = await build_container()
    app.state.container = container

    await container.start()

    warmup_enabled = os.getenv(
        "MOJING_SEMANTIC_ROUTER_WARMUP_ON_STARTUP", "true"
    ).strip().lower() not in ("false", "0", "no")
    if warmup_enabled:
        try:
            await asyncio.to_thread(warmup_semantic_router)
        except Exception as exc:
            logger.error(
                "语义路由器启动预热失败，将按懒加载/Fail-Open 运行: {}: {}",
                type(exc).__name__,
                exc,
            )


async def shutdown() -> None:
    container = getattr(app.state, "container", None)
    if container is None:
        return

    await container.stop()
