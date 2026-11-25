"""Mojing API Server — V3 兼容 V2 接口规范

Endpoints:
  POST /agent/ingress       — 统一 Agent ingress，支持 app / device / system_activation
  GET  /admin               — Dev 调试页面
  GET  /health              — 健康检查
"""

from __future__ import annotations

import asyncio
import hmac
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
from Mojing.config import make_backend_agent_projection_token
from Mojing.infra.rate_limiter import Priority, make_rate_limiter
from Mojing.runtime.snowflake import next_uuidv7_trace_id


_PUBLIC_PROBE_PATHS = frozenset({
    "/health",
    "/health/metrics",
    "/healthz",
    "/readyz",
    "/metrics",
})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


def _is_public_probe_path(path: str) -> bool:
    if path in _PUBLIC_PROBE_PATHS:
        return True
    return path.startswith("/health/")


def _is_local_benchmark_bypass_allowed(request: Request) -> bool:
    env_flag = os.getenv("MOJING_ALLOW_LOCAL_BENCHMARK_DIRECT", "").strip().lower()
    if env_flag not in {"1", "true", "yes"}:
        return False
    run_env = (
        os.getenv("ENV") or os.getenv("MOJING_ENV") or os.getenv("APP_ENV") or ""
    ).strip().lower()
    if run_env in {"prod", "production"}:
        return False
    bench_hdr = request.headers.get("X-Mojing-Direct-Benchmark", "").strip()
    if bench_hdr != "virtual-mirror-local":
        return False
    client_host = (request.client.host if request.client else "") or ""
    return client_host in _LOOPBACK_HOSTS


def _has_valid_internal_gateway_auth(request: Request) -> bool:
    from Mojing.api.request_link import has_valid_internal_gateway_auth

    return has_valid_internal_gateway_auth(request)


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


@app.middleware("http")
async def internal_gateway_auth_middleware(request: Request, call_next):
    """唯一大门内部鉴权门禁（G-SEC-01）：拦截未携带网关/业务总管凭证的直连 :8003 请求。"""
    if _is_public_probe_path(request.url.path):
        return await call_next(request)
    if _has_valid_internal_gateway_auth(request) or _is_local_benchmark_bypass_allowed(request):
        return await call_next(request)
    trace_id = getattr(request.state, "trace_id", None)
    return JSONResponse(
        make_error_payload(
            "Direct access to mojing_agent is forbidden; route requests through mojing-backend gateway",
            code="SERVICE_AUTH_INVALID",
            trace_id=trace_id,
        ),
        status_code=401,
    )


@app.middleware("http")
async def trace_header_middleware(request: Request, call_next):
    """在响应头回显 ''X-Trace-Id''，并为每个 HTTP 请求包裹 OpenTelemetry 链路追踪 Span。"""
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

    lifecycle = getattr(container, "lifecycle", None)
    cron_sched = getattr(lifecycle, "cron_scheduler", None)
    cron_repo = getattr(cron_sched, "_repo", None)
    if cron_repo is not None:
        import inspect
        from Mojing.agent.background.cron_scheduler import ensure_system_dream_cron_job
        from Mojing.storage.cron_repo import CronRepository

        if isinstance(cron_repo, CronRepository) or inspect.iscoroutinefunction(
            getattr(cron_repo, "add", None)
        ):
            job_id = await ensure_system_dream_cron_job(cron_repo)
            logger.info("System daily Dream cron job ensured: job_id={}", job_id)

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

    prefix_warmup_enabled = os.getenv(
        "MOJING_PREFIX_CACHE_WARMUP_ON_STARTUP", "true"
    ).strip().lower() not in ("false", "0", "no")
    if prefix_warmup_enabled:
        app.state.prefix_cache_warmup_task = asyncio.create_task(
            _warmup_prefix_caches_bg(container)
        )


async def _warmup_prefix_caches_bg(container) -> None:
    """后台异步预热主对话静态前缀缓存（L1+L2+L3），避免首个 hard 回合支付 3~5s 冷建表延迟。"""
    import time

    from Mojing.agent.shared import (
        MOJING_SHARED_PREFIX_CACHE_SESSION_KEY,
        MOJING_SHARED_PREFIX_CACHE_TENANT_KEY,
    )
    from Mojing.journey.stages import DEFAULT_JOURNEY_STAGE, JOURNEY_STAGE_MATURE
    from Mojing.llm.volcengine_chat_model import (
        VolcengineChatModel,
        _convert_openai_tools_to_responses,
    )

    llm = getattr(container, "llm", None)
    lite_llm = getattr(container, "lite_llm", None)
    mini_llm = getattr(container, "mini_llm", None)
    main_agent = getattr(container, "main_agent", None)
    models_to_warm: list[tuple[str, VolcengineChatModel]] = []
    seen_model_names: set[str] = set()
    for tier_name, candidate_llm in (("pro", llm), ("lite", lite_llm), ("mini", mini_llm)):
        if (
            isinstance(candidate_llm, VolcengineChatModel)
            and getattr(candidate_llm.config, "prefix_cache", False)
            and str(getattr(candidate_llm.config, "api_key", "") or "").strip()
            and candidate_llm.config.model not in seen_model_names
        ):
            seen_model_names.add(candidate_llm.config.model)
            models_to_warm.append((tier_name, candidate_llm))
    if main_agent is None or not models_to_warm:
        return

    stages_to_warm: tuple[str, ...] = (DEFAULT_JOURNEY_STAGE,)
    for stage in stages_to_warm:
        try:
            builder = await main_agent.make_context_builder(
                MOJING_SHARED_PREFIX_CACHE_TENANT_KEY,
                stage=stage,
            )
            stable_parts = list(getattr(builder, "_stable_sections", []) or [])
            skill_reg = getattr(builder, "_skill_registry", None)
            if skill_reg is not None and getattr(builder, "_include_skill_index", False):
                idx = (
                    skill_reg.render_index()
                    if hasattr(skill_reg, "render_index")
                    else ""
                )
                if idx and idx.strip():
                    stable_parts.append(idx.strip())
            stable_prefix = "\n\n".join(
                str(s).strip() for s in stable_parts if str(s or "").strip()
            )
            session_registry = main_agent.make_tool_registry(
                MOJING_SHARED_PREFIX_CACHE_TENANT_KEY,
                stage=stage,
            )
            if hasattr(session_registry, "tools") and hasattr(
                session_registry, "visible_tool_names"
            ):
                vis_set = set(session_registry.visible_tool_names())
                tools_list = [
                    t
                    for t in list(session_registry.tools or [])
                    if getattr(t, "name", "") in vis_set
                ]
            else:
                raw_tools = getattr(session_registry, "_tools", None) or {}
                tools_list = (
                    list(raw_tools.values())
                    if isinstance(raw_tools, dict)
                    else list(raw_tools or [])
                )
            for tier_name, tier_llm in models_to_warm:
                t0 = time.perf_counter()
                bound_llm = tier_llm.bind_tools(tools_list) if tools_list else tier_llm
                responses_tools = _convert_openai_tools_to_responses(
                    getattr(bound_llm, "bound_tools", None)
                )
                entry = await bound_llm._ensure_prefix_cache(
                    lane=getattr(builder, "_cache_lane", "main_agent"),
                    tenant_key=getattr(
                        builder,
                        "_prefix_cache_tenant_key",
                        MOJING_SHARED_PREFIX_CACHE_TENANT_KEY,
                    ),
                    session_key=getattr(
                        builder,
                        "_prefix_cache_session_key",
                        MOJING_SHARED_PREFIX_CACHE_SESSION_KEY,
                    ),
                    stable_prefix=stable_prefix,
                    tools=responses_tools,
                )
                elapsed = (time.perf_counter() - t0) * 1000.0
                logger.info(
                    "🔥 前缀缓存启动预热完成 tier={} model={} stage={} response_id={} elapsed_ms={:.1f}",
                    tier_name,
                    tier_llm.config.model,
                    stage,
                    getattr(entry, "response_id", None),
                    elapsed,
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "前缀缓存启动预热失败（不影响正常惰性建缓存）stage={}: {}: {}",
                stage,
                type(exc).__name__,
                exc,
            )


async def shutdown() -> None:
    warmup_task = getattr(app.state, "prefix_cache_warmup_task", None)
    if warmup_task is not None and not warmup_task.done():
        warmup_task.cancel()
        try:
            await warmup_task
        except asyncio.CancelledError:
            logger.debug("prefix cache warmup task cancelled during shutdown")

    container = getattr(app.state, "container", None)
    if container is None:
        return

    await container.stop()
