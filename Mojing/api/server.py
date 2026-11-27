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
    await _prewarm_hot_chat_components(container, warmup_router=warmup_enabled)

    prefix_warmup_enabled = os.getenv(
        "MOJING_PREFIX_CACHE_WARMUP_ON_STARTUP", "true"
    ).strip().lower() not in ("false", "0", "no")
    if prefix_warmup_enabled:
        app.state.prefix_cache_warmup_task = asyncio.create_task(
            _periodic_prefix_cache_renewal_loop(container)
        )


DEFAULT_PREFIX_CACHE_RENEW_INTERVAL_S = 2700.0


async def _warm_model_tls_pool(model_inst: object) -> None:
    hc = getattr(model_inst, "_http_client", None)
    cfg = getattr(model_inst, "config", None)
    base = str(getattr(cfg, "api_base", "") or "").rstrip("/")
    if hc is None or not base:
        return
    try:
        await hc.get(f"{base}/models", timeout=5.0)
    except Exception as exc:
        logger.debug(
            "TLS pool warmup skipped model={}: {}",
            getattr(cfg, "model", "?"),
            exc,
        )


async def _prewarm_hot_chat_components(
    container, *, warmup_router: bool = True
) -> None:
    """lifespan 启动阶段同步预热 Langfuse、chat 通道模型连接池与 ONNX 语义路由，消除首句冷启动。"""
    import time

    t0 = time.perf_counter()
    try:
        from Mojing.infra.langfuse_client import get_telemetry

        get_telemetry()
    except Exception as exc:
        logger.debug("Langfuse startup pre-init skipped: {}", exc)

    chat_mini_llm = None
    try:
        from Mojing.agent.turn_orchestrator import _resolve_mini_chat_model

        chat_mini_llm = _resolve_mini_chat_model(
            container,
            fallback_chat_model=getattr(container, "lite_llm", None)
            or getattr(container, "llm", None),
            max_tokens=96,
            temperature=0.5,
        )
    except Exception as exc:
        logger.debug("Chat mini model startup pre-init skipped: {}", exc)

    if warmup_router:
        try:
            from Mojing.agent.router import aclassify_turn_intent_detailed

            await asyncio.to_thread(warmup_semantic_router)
            await aclassify_turn_intent_detailed("今天脸上有点干怎么护肤")
        except Exception as exc:
            logger.error(
                "语义路由器启动预热失败，将按懒加载/Fail-Open 运行: {}: {}",
                type(exc).__name__,
                exc,
            )

    seen_ids: set[int] = set()
    unique_models: list[object] = []
    for m in (
        getattr(container, "llm", None),
        getattr(container, "lite_llm", None),
        getattr(container, "mini_llm", None),
        getattr(container, "hook_llm", None),
        chat_mini_llm,
    ):
        if m is not None and id(m) not in seen_ids:
            seen_ids.add(id(m))
            unique_models.append(m)

    if unique_models:
        await asyncio.gather(
            *(_warm_model_tls_pool(m) for m in unique_models),
            return_exceptions=True,
        )
    logger.info(
        "⚡ 热对话组件启动预热完成: models={} router={} elapsed_ms={:.1f}",
        len(unique_models),
        warmup_router,
        (time.perf_counter() - t0) * 1000.0,
    )


async def _periodic_prefix_cache_renewal_loop(
    container, *, interval_s: float | None = None
) -> None:
    """启动后立即预热常驻前缀缓存，并每 45 分钟（早于 3600s TTL）自动续期刷新。"""
    if interval_s is None:
        raw_interval = os.getenv("MOJING_PREFIX_CACHE_RENEW_INTERVAL_S", "").strip()
        try:
            interval_s = (
                max(60.0, float(raw_interval))
                if raw_interval
                else DEFAULT_PREFIX_CACHE_RENEW_INTERVAL_S
            )
        except ValueError:
            interval_s = DEFAULT_PREFIX_CACHE_RENEW_INTERVAL_S

    await _warmup_prefix_caches_bg(container, force_refresh=False)
    while True:
        await asyncio.sleep(interval_s)
        try:
            await _warmup_prefix_caches_bg(container, force_refresh=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "周期前缀缓存自动续期失败（下周期重试）: {}: {}",
                type(exc).__name__,
                exc,
            )


async def _warmup_prefix_caches_bg(container, *, force_refresh: bool = False) -> None:
    """后台异步预热/续期主对话静态前缀缓存（L1+L2+L3），避免冷建表或 1h TTL 过期毛刺。"""
    import inspect
    import time

    from typing import Any

    from Mojing.agent.shared import (
        MOJING_SHARED_PREFIX_CACHE_SESSION_KEY,
        MOJING_SHARED_PREFIX_CACHE_TENANT_KEY,
    )
    from Mojing.agent.shared.capabilities import AgentCapabilities
    from Mojing.journey.stages import DEFAULT_JOURNEY_STAGE
    from Mojing.llm.volcengine_chat_model import (
        VolcengineChatModel,
        _convert_openai_tools_to_responses,
    )

    llm = getattr(container, "llm", None)
    lite_llm = getattr(container, "lite_llm", None)
    mini_llm = getattr(container, "mini_llm", None)
    hook_llm = getattr(container, "hook_llm", None)
    chat_mini_llm = getattr(container, "_langgraph_mini_chat_model", None)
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

    seen_pool_ids: set[int] = set()
    pool_models: list[Any] = []
    for m in (llm, lite_llm, mini_llm, hook_llm, chat_mini_llm):
        if m is not None and id(m) not in seen_pool_ids:
            seen_pool_ids.add(id(m))
            pool_models.append(m)
    await asyncio.gather(
        *(_warm_model_tls_pool(m) for m in pool_models),
        return_exceptions=True,
    )

    extra_tool_bundles: tuple[tuple[str, ...], ...] = (
        (),
        ("analyze_image",),
        ("generate_skin_diary",),
        ("deep_research",),
        ("generate_skin_diary", "deep_research"),
        ("manage_reminder",),
        ("remember",),
        ("mutate_skincare_cabinet",),
        ("mutate_skincare_cabinet", "analyze_image"),
    )
    for surface in ("app", "device"):
        try:
            dev_modes: tuple[bool, ...] = (False, True) if surface == "app" else (True,)
            base_caps = AgentCapabilities(prompt_surface=surface, device_enabled=dev_modes[0])
            builder = await main_agent.make_context_builder(
                MOJING_SHARED_PREFIX_CACHE_TENANT_KEY,
                stage=DEFAULT_JOURNEY_STAGE,
                capabilities=base_caps,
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
            bundles = extra_tool_bundles if surface == "app" else ((),)
            for dev_enabled in dev_modes:
                caps = AgentCapabilities(prompt_surface=surface, device_enabled=dev_enabled)
                for extra_tools in bundles:
                    session_registry = main_agent.make_tool_registry(
                        MOJING_SHARED_PREFIX_CACHE_TENANT_KEY,
                        stage=DEFAULT_JOURNEY_STAGE,
                        capabilities=caps,
                    )
                    exp_state = getattr(session_registry, "exposure_state", None)
                    if extra_tools and exp_state is not None and hasattr(exp_state, "expose"):
                        exp_state.expose(*extra_tools)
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

                    async def _warm_tier(
                        t_name: str,
                        t_llm: VolcengineChatModel,
                        t_list: list[Any],
                        surf_name: str,
                        ex_tools: tuple[str, ...],
                        is_dev: bool = dev_enabled,
                    ) -> None:
                        t0 = time.perf_counter()
                        bound_llm = t_llm.bind_tools(t_list) if t_list else t_llm
                        responses_tools = _convert_openai_tools_to_responses(
                            getattr(bound_llm, "bound_tools", None)
                        )
                        ensure_fn = bound_llm._ensure_prefix_cache
                        ensure_kwargs: dict[str, Any] = {
                            "lane": getattr(builder, "_cache_lane", "main_agent"),
                            "tenant_key": getattr(
                                builder,
                                "_prefix_cache_tenant_key",
                                MOJING_SHARED_PREFIX_CACHE_TENANT_KEY,
                            ),
                            "session_key": getattr(
                                builder,
                                "_prefix_cache_session_key",
                                MOJING_SHARED_PREFIX_CACHE_SESSION_KEY,
                            ),
                            "stable_prefix": stable_prefix,
                            "tools": responses_tools,
                        }
                        if "force_refresh" in inspect.signature(ensure_fn).parameters:
                            ensure_kwargs["force_refresh"] = force_refresh
                        entry = await ensure_fn(**ensure_kwargs)
                        elapsed = (time.perf_counter() - t0) * 1000.0
                        logger.info(
                            "🔥 前缀缓存{}完成 tier={} model={} surface={} dev={} extra={} response_id={} elapsed_ms={:.1f}",
                            "周期续期" if force_refresh else "启动预热",
                            t_name,
                            t_llm.config.model,
                            surf_name,
                            is_dev,
                            "+".join(ex_tools) or "resident",
                            getattr(entry, "response_id", None),
                            elapsed,
                        )

                    await asyncio.gather(
                        *(
                            _warm_tier(
                                tier_name,
                                tier_llm,
                                tools_list,
                                surface,
                                extra_tools,
                            )
                            for tier_name, tier_llm in models_to_warm
                        )
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "前缀缓存启动预热失败（不影响正常惰性建缓存）surface={}: {}: {}",
                surface,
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

    ingest_worker = getattr(app.state, "ingest_worker", None)
    if ingest_worker is not None and hasattr(ingest_worker, "stop"):
        await ingest_worker.stop()

    try:
        from Mojing.rag.embedder import aclose_embedder_http_clients
        from Mojing.services.weather import aclose_qweather_http_clients

        await aclose_qweather_http_clients()
        await aclose_embedder_http_clients()
    except Exception as exc:
        logger.debug("module HTTP pool shutdown cleanup warning: {}", exc)

    container = getattr(app.state, "container", None)
    if container is None:
        return

    await container.stop()
