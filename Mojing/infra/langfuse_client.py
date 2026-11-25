"""Mojing Agent Langfuse 可观测性与全链路分布式 Trace 追踪系统。

功能定位：
1. 生产级 LLM 可观测性与评测闭环：接入 Langfuse v4/v5 OpenTelemetry Ingestion；
2. 隔离与零污染：
   - 当处于 pytest 单测环境(PYTEST_CURRENT_TEST 且未显式开启 MOJING_LANGFUSE_FORCE_ENABLE=1)
     或显式关闭(MOJING_LANGFUSE_DISABLED=1)时自动降级为 No-op，避免单测数据污染线上看板；
   - 使用独立 OpenTelemetry TracerProvider 与上下文 ID 生成器，既保证 Root Span 无悬空父级
     (parentObservationId=null)，又与网关 'X-Trace-Id' 保持一致，同时不劫持外部 OTel Span；
3. 完整子阶段追踪树与精确耗时：
   - Trace Root ('dialogue_turn') -> 'intent_router' -> 'retriever:*' -> 'tool:*' -> 'llm' ('completion_start_time' TTFT)；
   - 使用 'propagate_attributes' 向所有子 Span 传播 'user.id' / 'session.id' / 'langfuse.trace.name' / 'tags'，
     确保 Langfuse 'Sessions' 与 'Users' 聚合统计(Token / 花费 / 时长)准确非零；
4. 火山方舟 Doubao 计费核算与在线质量评分(Scores)：
   - 对 cached_tokens 去重拆分未命中输入与前缀缓存命中，并计算精确 'cost_details'；
   - 回合结束自动上报 'ttft_ms'、'ttft_sla_pass'、'prefix_cache_hit_rate'、'factuality_guardrail_pass'、
     'tool_success_rate'、'user_no_correction' 等标准化在线护栏评分。
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from loguru import logger

try:
    from langfuse import Langfuse, propagate_attributes

    _LANGFUSE_AVAILABLE = True
except ImportError:
    Langfuse = None  # type: ignore[assignment]
    propagate_attributes = None  # type: ignore[assignment]
    _LANGFUSE_AVAILABLE = False

try:
    from opentelemetry import context as otel_context
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.id_generator import RandomIdGenerator

    _OTEL_SDK_AVAILABLE = True
except ImportError:
    otel_context = None  # type: ignore[assignment]
    TracerProvider = None  # type: ignore[assignment]
    RandomIdGenerator = object  # type: ignore[assignment,misc]
    _OTEL_SDK_AVAILABLE = False


_TRACE_ID_OVERRIDE: ContextVar[int | None] = ContextVar(
    "mojing_langfuse_trace_id_override", default=None
)

# 火山方舟 Doubao 2.0 系列默认参考单价(USD / 1M tokens；可通过 MOJING_MODEL_PRICING_USD_PER_1M 覆盖)
# 按 1 USD ≈ 7.2 CNY 换算，支持 prefix cache 读缓存 80% 折扣。
_DEFAULT_MODEL_PRICING_USD_PER_1M: dict[str, dict[str, float]] = {
    "doubao-seed-2-0-pro": {"input": 0.55, "cached_input": 0.11, "output": 2.20},
    "doubao-seed-2-0-lite": {"input": 0.20, "cached_input": 0.04, "output": 0.60},
    "doubao-seed-2-0-mini": {"input": 0.08, "cached_input": 0.016, "output": 0.28},
}


class _ContextTraceIdGenerator(RandomIdGenerator):  # type: ignore[misc]
    """优先使用当前协程绑定的 Mojing Turn TraceId，确保前后端与 Langfuse Trace ID 一致。"""

    def generate_trace_id(self) -> int:
        override = _TRACE_ID_OVERRIDE.get()
        if override is not None:
            return override
        return super().generate_trace_id()


def _normalize_otel_trace_id(trace_id: str | None) -> int | None:
    if not trace_id:
        return None
    from Mojing.api.request_link import normalize_trace_id

    cleaned = normalize_trace_id(trace_id)
    if len(cleaned) != 32:
        return None
    try:
        val = int(cleaned, 16)
    except ValueError:
        return None
    return val if val > 0 else None


def _sanitize_langfuse_id(value: str | None) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.isascii():
        return text[:200]
    encoded = text.encode("ascii", errors="ignore").decode("ascii").strip()
    return (encoded or "non_ascii_id")[:200]


def _load_model_pricing_table() -> dict[str, dict[str, float]]:
    table = {k: dict(v) for k, v in _DEFAULT_MODEL_PRICING_USD_PER_1M.items()}
    raw = os.getenv("MOJING_MODEL_PRICING_USD_PER_1M", "").strip()
    if not raw:
        return table
    try:
        custom = json.loads(raw)
        if isinstance(custom, dict):
            for name, rates in custom.items():
                if isinstance(rates, dict):
                    table[str(name).strip().lower()] = {
                        "input": float(rates.get("input", 0.0)),
                        "cached_input": float(
                            rates.get(
                                "cached_input", float(rates.get("input", 0.0)) * 0.2
                            )
                        ),
                        "output": float(rates.get("output", 0.0)),
                    }
    except Exception as exc:
        logger.warning("MOJING_MODEL_PRICING_USD_PER_1M parse failed: {}", exc)
    return table


def _lookup_model_pricing(model: str) -> dict[str, float] | None:
    table = _load_model_pricing_table()
    norm = str(model or "").strip().lower()
    if not norm:
        return None
    if norm in table:
        return table[norm]
    for prefix, rates in table.items():
        if norm.startswith(prefix) or prefix in norm:
            return rates
    if "pro" in norm:
        return table.get("doubao-seed-2-0-pro")
    if "lite" in norm:
        return table.get("doubao-seed-2-0-lite")
    if "mini" in norm:
        return table.get("doubao-seed-2-0-mini")
    return None


def compute_generation_cost_and_usage(
    model: str, usage: Mapping[str, Any] | None
) -> tuple[dict[str, int] | None, dict[str, float] | None]:
    """将火山方舟 Token 计数归一化为无重复计数的 Langfuse usage_details，并计算 USD cost_details。

    火山方舟 'usage.input_tokens' 已包含 'cached_tokens'；若直接把 'input_tokens' 赋给
    Langfuse 的 'input' 并同时传 'cache_read_input_tokens'，会导致总额重复翻倍。
    此处拆分为 'input = max(0, total_input - cached)' 与 'cache_read_input_tokens = cached'。
    """
    if not usage:
        return None, None

    if "input_tokens" in usage or "cached_tokens" in usage:
        total_input = max(0, int(usage.get("input_tokens") or 0))
        cached = max(0, min(total_input, int(usage.get("cached_tokens") or 0)))
        uncached_input = total_input - cached
        output = max(0, int(usage.get("output_tokens") or usage.get("output") or 0))
    else:
        raw_input = max(0, int(usage.get("input") or 0))
        raw_cached = max(0, int(usage.get("cache_read_input_tokens") or 0))
        output = max(0, int(usage.get("output") or 0))
        explicit_total = usage.get("total")
        if explicit_total is not None:
            uncached_input = raw_input
            cached = raw_cached
            total_input = raw_input + raw_cached
        else:
            # 未显式给 total 时兼容“未扣减 cached 的 total_input”传参方式
            cached = (
                min(raw_input, raw_cached) if raw_input >= raw_cached else raw_cached
            )
            total_input = (
                raw_input if raw_input >= raw_cached else (raw_input + raw_cached)
            )
            uncached_input = max(0, total_input - cached)

    usage_details: dict[str, int] = {
        "input": uncached_input,
        "output": output,
        "total": total_input + output,
    }
    if cached > 0:
        usage_details["cache_read_input_tokens"] = cached

    rates = _lookup_model_pricing(model)
    if rates is None:
        return usage_details, None

    uncached_cost = (uncached_input / 1_000_000.0) * rates["input"]
    cached_cost = (cached / 1_000_000.0) * rates["cached_input"]
    output_cost = (output / 1_000_000.0) * rates["output"]
    total_input_cost = uncached_cost + cached_cost
    total_cost = total_input_cost + output_cost
    cost_details = {
        "input": round(total_input_cost, 8),
        "output": round(output_cost, 8),
        "total": round(total_cost, 8),
    }
    return usage_details, cost_details


class _NoopSpan:
    def span(self, *args, **kwargs) -> _NoopSpan:
        return self

    def generation(self, *args, **kwargs) -> _NoopSpan:
        return self

    def end(self, *args, **kwargs) -> None:
        pass

    def update(self, *args, **kwargs) -> None:
        pass


class _NoopTrace(_NoopSpan):
    def update(self, *args, **kwargs) -> None:
        pass


def _build_langfuse_proxy_kwargs(
    *, host: str, public_key: str, secret_key: str
) -> dict[str, Any]:
    """根据 MOJING_LANGFUSE_PROXY 构造独立于国内业务流量的 Langfuse HTTP/OTLP 代理配置。

    支持：
    - 未设置：遵循默认环境行为；
    - 'direct' / 'none' / '0'：显式关闭代理直连（trust_env=False）；
    - 'http://...' / 'https://...' / 'socks5://...'：仅 Langfuse REST 与 OTLP 上报走该代理，
      不影响火山方舟 LLM、Go 网关、天气与 MQTT 的国内直连。
    """
    raw = os.getenv("MOJING_LANGFUSE_PROXY", "").strip()
    if not raw:
        return {}
    import base64

    import httpx

    kwargs: dict[str, Any] = {}
    if raw.lower() in {"direct", "none", "0", "false"}:
        kwargs["httpx_client"] = httpx.Client(timeout=15.0, trust_env=False)
        proxy_map: dict[str, str] | None = None
    else:
        kwargs["httpx_client"] = httpx.Client(
            proxy=raw, timeout=15.0, trust_env=False
        )
        proxy_map = {"http": raw, "https": raw}

    try:
        import requests
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )

        sess = requests.Session()
        sess.trust_env = False
        if proxy_map is not None:
            sess.proxies.update(proxy_map)
        auth_b64 = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
        endpoint = f"{host.rstrip('/')}/api/public/otel/v1/traces"
        kwargs["span_exporter"] = OTLPSpanExporter(
            endpoint=endpoint,
            headers={"Authorization": f"Basic {auth_b64}"},
            session=sess,
            timeout=15,
        )
    except Exception as exc:
        logger.debug("Langfuse custom OTLPSpanExporter skipped: {}", exc)
    return kwargs


class MojingTelemetry:
    """Langfuse 遥测门面(Facade)，支持配置自适应、属性传播与全链路评分埋点。"""

    _instance: MojingTelemetry | None = None
    _client: Any = None
    _enabled: bool = False

    def __init__(self) -> None:
        self._prompt_version_cache: dict[tuple[str, str], tuple[int, float]] = {}
        self._prompt_version_lock = threading.Lock()
        if os.getenv("MOJING_LANGFUSE_DISABLED") == "1" or (
            os.getenv("PYTEST_CURRENT_TEST")
            and os.getenv("MOJING_LANGFUSE_FORCE_ENABLE") != "1"
        ):
            self._client = None
            self._enabled = False
            logger.debug("Langfuse 在测试/显式禁用环境中保持静默 No-op")
            return

        public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
        secret_key = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
        host = (
            os.getenv("LANGFUSE_HOST", "").strip()
            or os.getenv("LANGFUSE_BASE_URL", "").strip()
            or "https://cloud.langfuse.com"
        )

        if _LANGFUSE_AVAILABLE and Langfuse is not None and public_key and secret_key:
            try:
                init_kwargs: dict[str, Any] = {
                    "public_key": public_key,
                    "secret_key": secret_key,
                    "host": host,
                }
                lf_proxy_cfg = _build_langfuse_proxy_kwargs(
                    host=host, public_key=public_key, secret_key=secret_key
                )
                init_kwargs.update(lf_proxy_cfg)
                if (
                    _OTEL_SDK_AVAILABLE
                    and TracerProvider is not None
                    and isinstance(Langfuse, type)
                    and os.getenv("MOJING_LANGFUSE_ISOLATED_TRACER", "1") != "0"
                ):
                    init_kwargs["tracer_provider"] = TracerProvider(
                        id_generator=_ContextTraceIdGenerator()
                    )
                self._client = Langfuse(**init_kwargs)
                self._enabled = True
                logger.info(
                    "🔭 Langfuse 分布式 Trace 遥测已就绪: host={} proxy_mode={}",
                    host,
                    os.getenv("MOJING_LANGFUSE_PROXY", "").strip() or "env-default",
                )
            except Exception as e:
                logger.warning("⚠️ Langfuse 初始化失败，降级为 No-op: {}", e)
                self._client = None
                self._enabled = False
        else:
            self._client = None
            self._enabled = False
            if not _LANGFUSE_AVAILABLE:
                logger.debug("Langfuse SDK 未安装，遥测处于静默模式")
            else:
                logger.debug("未配置 LANGFUSE_PUBLIC_KEY/SECRET_KEY，遥测处于静默模式")

    @classmethod
    def get_instance(cls) -> MojingTelemetry:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance_for_tests(cls) -> None:
        cls._instance = None

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    @property
    def client(self) -> Any:
        return self._client

    def resolve_managed_prompt_version(
        self,
        prompt_name: str,
        *,
        label: str = "production",
        fallback_version: int = 1,
        cache_ttl_seconds: int = 300,
    ) -> int:
        """动态解析 Langfuse Prompt 当前激活标签对应的版本号(带线程安全 TTL 缓存与失败回退)。"""
        if not self._enabled or self._client is None:
            return int(fallback_version)

        cache_key = (str(prompt_name), str(label))
        now = time.monotonic()
        with self._prompt_version_lock:
            cached = self._prompt_version_cache.get(cache_key)
            if cached is not None and now < cached[1]:
                return cached[0]

        ttl = max(1, int(cache_ttl_seconds))
        try:
            prompt_obj = self._client.get_prompt(
                prompt_name,
                label=label,
                type="text",
                cache_ttl_seconds=ttl,
                fetch_timeout_seconds=2,
                max_retries=1,
            )
            raw_ver = getattr(prompt_obj, "version", None)
            version = int(raw_ver) if raw_ver is not None else int(fallback_version)
            with self._prompt_version_lock:
                self._prompt_version_cache[cache_key] = (
                    version,
                    time.monotonic() + ttl,
                )
            return version
        except Exception as exc:
            logger.warning(
                "Langfuse resolve_managed_prompt_version failed (using fallback v{}): name={} label={} err={}",
                fallback_version,
                prompt_name,
                label,
                exc,
            )
            err_ttl = min(30, ttl)
            with self._prompt_version_lock:
                self._prompt_version_cache[cache_key] = (
                    int(fallback_version),
                    time.monotonic() + err_ttl,
                )
            return int(fallback_version)

    @contextmanager
    def _clean_root_otel_context(self, trace_id: str | None = None):
        ctx_token = None
        tid_token = None
        try:
            if _OTEL_SDK_AVAILABLE and otel_context is not None:
                ctx_token = otel_context.attach(otel_context.Context())
            tid_int = _normalize_otel_trace_id(trace_id)
            if tid_int is not None:
                tid_token = _TRACE_ID_OVERRIDE.set(tid_int)
            yield
        finally:
            if tid_token is not None:
                _TRACE_ID_OVERRIDE.reset(tid_token)
            if ctx_token is not None and otel_context is not None:
                otel_context.detach(ctx_token)

    @contextmanager
    def _propagate_trace_attrs(
        self,
        *,
        user_id: str | None,
        session_id: str | None,
        tags: list[str] | None,
        trace_name: str = "dialogue_turn",
    ):
        if propagate_attributes is None:
            yield
            return
        with propagate_attributes(
            user_id=user_id,
            session_id=session_id,
            tags=tags,
            trace_name=trace_name,
        ):
            yield

    @staticmethod
    def _apply_span_timing_and_end(
        obs: Any,
        *,
        start_time_ns: int | None = None,
        end_time_ns: int | None = None,
    ) -> None:
        if start_time_ns is not None and hasattr(obs, "_otel_span"):
            otel_span = obs._otel_span
            if hasattr(otel_span, "_start_time"):
                try:
                    otel_span._start_time = int(start_time_ns)
                except Exception as exc:
                    logger.debug(
                        "Langfuse _otel_span._start_time override skipped: {}", exc
                    )
        if not hasattr(obs, "end"):
            return
        if end_time_ns is not None:
            eff_end = int(end_time_ns)
            if start_time_ns is not None and eff_end < int(start_time_ns):
                eff_end = int(start_time_ns)
            try:
                obs.end(end_time=eff_end)
                return
            except TypeError as exc:
                logger.debug("Langfuse obs.end(end_time=...) unsupported: {}", exc)
        obs.end()

    def start_trace(
        self,
        *,
        trace_id: str | None = None,
        session_id: str,
        user_id: str,
        input_text: str,
        prompt_surface: str = "app",
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        """开始一次对话 Root Trace，并通过 OpenTelemetry 传播上下文绑定用户、会话与标签。"""
        if not self._enabled or self._client is None:
            return _NoopTrace()

        meta = dict(metadata or {})
        meta["prompt_surface"] = prompt_surface
        clean_trace_id = str(trace_id or "").strip()
        if clean_trace_id:
            meta["x_trace_id"] = clean_trace_id
            meta["trace_id"] = clean_trace_id
        all_tags = ["mojing_agent", prompt_surface]
        if tags:
            all_tags.extend(str(t) for t in tags if t)

        clean_user_id = _sanitize_langfuse_id(user_id)
        clean_session_id = _sanitize_langfuse_id(session_id)
        clean_tags = [t for t in (_sanitize_langfuse_id(x) for x in all_tags) if t]

        try:
            if hasattr(self._client, "start_observation"):
                with (
                    self._clean_root_otel_context(trace_id),
                    self._propagate_trace_attrs(
                        user_id=clean_user_id,
                        session_id=clean_session_id,
                        tags=clean_tags,
                        trace_name="dialogue_turn",
                    ),
                ):
                    root = self._client.start_observation(
                        name="dialogue_turn",
                        input=input_text,
                        metadata=meta,
                    )
                try:
                    root._mojing_user_id = clean_user_id
                    root._mojing_session_id = clean_session_id
                    root._mojing_tags = clean_tags
                    root._mojing_ended = False
                    if clean_trace_id:
                        root._mojing_x_trace_id = clean_trace_id
                except Exception as exc:
                    logger.debug("Langfuse root trace tag attach skipped: {}", exc)
                return root
            if hasattr(self._client, "trace"):
                return self._client.trace(
                    id=trace_id,
                    name="dialogue_turn",
                    user_id=clean_user_id,
                    session_id=clean_session_id,
                    input=input_text,
                    tags=clean_tags,
                    metadata=meta,
                )
            return _NoopTrace()
        except Exception as e:
            logger.warning("Langfuse start_trace error: {}", e)
            return _NoopTrace()

    def trace_child_span(
        self,
        trace: Any,
        *,
        name: str,
        as_type: str = "span",
        start_time_ns: int | None = None,
        end_time_ns: int | None = None,
        input_data: Any = None,
        output_data: Any = None,
        metadata: dict[str, Any] | None = None,
        level: str | None = None,
        status_message: str | None = None,
    ) -> None:
        """在 Root Trace 下挂接 router/retriever/tool 子观测并保留真实起止时间戳。"""
        if not self._enabled or isinstance(trace, _NoopSpan):
            return
        from Mojing.infra.pii_redactor import sanitize_observability_value

        clean_input = sanitize_observability_value(input_data)
        clean_output = sanitize_observability_value(output_data)
        clean_meta = sanitize_observability_value(metadata or {})
        try:
            if hasattr(trace, "start_observation"):
                with self._propagate_trace_attrs(
                    user_id=getattr(trace, "_mojing_user_id", None),
                    session_id=getattr(trace, "_mojing_session_id", None),
                    tags=getattr(trace, "_mojing_tags", None),
                    trace_name="dialogue_turn",
                ):
                    span = trace.start_observation(
                        name=name,
                        as_type=as_type,
                        input=clean_input,
                        output=clean_output,
                        metadata=clean_meta,
                        level=level,
                        status_message=status_message,
                    )
                self._apply_span_timing_and_end(
                    span, start_time_ns=start_time_ns, end_time_ns=end_time_ns
                )
            elif hasattr(trace, "span"):
                trace.span(
                    name=name,
                    metadata=metadata or {},
                    input=input_data,
                    output=output_data,
                )
        except Exception as e:
            logger.warning("Langfuse trace_child_span error (name={}): {}", name, e)

    def trace_router_span(
        self,
        trace: Any,
        *,
        lane: str,
        duration_ms: float,
        start_time_ns: int | None = None,
        end_time_ns: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """记录意图路由分流决策。"""
        meta = dict(metadata or {})
        meta.update({"lane": lane, "decision_duration_ms": duration_ms})
        self.trace_child_span(
            trace,
            name="intent_router",
            as_type="chain",
            start_time_ns=start_time_ns,
            end_time_ns=end_time_ns,
            input_data={"lane": lane},
            output_data={"decision": lane},
            metadata=meta,
        )

    def trace_generation(
        self,
        trace: Any,
        *,
        name: str,
        model: str,
        prompt: Any,
        completion: Any,
        usage: dict[str, int] | None = None,
        metadata: dict[str, Any] | None = None,
        start_time_ns: int | None = None,
        end_time_ns: int | None = None,
        completion_start_time: datetime | None = None,
        cost_details: dict[str, float] | None = None,
        prompt_name: str | None = None,
        prompt_version: int | None = None,
    ) -> None:
        """记录大模型单次生成(含真实耗时、TTFT、无重复 Token 计数与 Doubao USD 成本)。"""
        if not self._enabled or isinstance(trace, _NoopSpan):
            return
        usage_details, computed_cost = compute_generation_cost_and_usage(model, usage)
        eff_cost = cost_details if cost_details is not None else computed_cost
        try:
            if hasattr(trace, "start_observation"):
                with self._propagate_trace_attrs(
                    user_id=getattr(trace, "_mojing_user_id", None),
                    session_id=getattr(trace, "_mojing_session_id", None),
                    tags=getattr(trace, "_mojing_tags", None),
                    trace_name="dialogue_turn",
                ):
                    gen = trace.start_observation(
                        name=name,
                        as_type="generation",
                        model=model,
                        input=prompt,
                        output=completion,
                        metadata=metadata or {},
                        completion_start_time=completion_start_time,
                        usage_details=usage_details,
                        cost_details=eff_cost,
                    )
                if prompt_name and hasattr(gen, "_otel_span"):
                    try:
                        from langfuse._client.attributes import (
                            LangfuseOtelSpanAttributes,
                        )

                        gen._otel_span.set_attribute(
                            LangfuseOtelSpanAttributes.OBSERVATION_PROMPT_NAME,
                            str(prompt_name),
                        )
                        gen._otel_span.set_attribute(
                            LangfuseOtelSpanAttributes.OBSERVATION_PROMPT_VERSION,
                            int(prompt_version or 1),
                        )
                    except Exception as exc:
                        logger.debug(
                            "Langfuse prompt_version attr set skipped: {}", exc
                        )
                self._apply_span_timing_and_end(
                    gen, start_time_ns=start_time_ns, end_time_ns=end_time_ns
                )
            elif hasattr(trace, "generation"):
                trace.generation(
                    name=name,
                    model=model,
                    input=prompt,
                    output=completion,
                    usage=usage_details or usage,
                    metadata=metadata or {},
                )
        except Exception as e:
            logger.warning("Langfuse trace_generation error: {}", e)

    def trace_tool_call(
        self,
        trace: Any,
        *,
        tool_name: str,
        arguments: dict[str, Any] | None,
        result: Any,
        duration_ms: float | None = None,
        start_time_ns: int | None = None,
        end_time_ns: int | None = None,
        failure: bool = False,
    ) -> None:
        """记录工具执行完整入参与返回（不截断，仅脱敏身份凭证与密钥）。"""
        from Mojing.infra.pii_redactor import (
            redact_for_observability,
            sanitize_observability_value,
        )

        meta: dict[str, Any] = {}
        if duration_ms is not None:
            meta["duration_ms"] = duration_ms
        clean_args = sanitize_observability_value(arguments or {})
        clean_result = (
            sanitize_observability_value(result)
            if isinstance(result, (dict, list))
            else redact_for_observability(str(result))
        )
        self.trace_child_span(
            trace,
            name=f"tool:{tool_name}",
            as_type="tool",
            start_time_ns=start_time_ns,
            end_time_ns=end_time_ns,
            input_data=clean_args,
            output_data=clean_result,
            metadata=meta,
            level="ERROR" if failure else None,
        )

    @staticmethod
    def _coerce_score_spec(
        name: str, spec: Any, *, trace_id: str | None = None
    ) -> tuple[float | int | str, str, str | None, str | None] | None:
        score_id: str | None = None
        if isinstance(spec, Mapping):
            value = spec.get("value")
            data_type = str(spec.get("data_type") or "NUMERIC")
            comment = spec.get("comment")
            score_id = spec.get("score_id")
        elif isinstance(spec, tuple):
            value = spec[0]
            data_type = str(spec[1]) if len(spec) > 1 and spec[1] else "NUMERIC"
            comment = spec[2] if len(spec) > 2 else None
            score_id = spec[3] if len(spec) > 3 else None
        else:
            value = spec
            if isinstance(spec, bool):
                data_type = "BOOLEAN"
            elif isinstance(spec, str):
                data_type = "CATEGORICAL"
            else:
                data_type = "NUMERIC"
            comment = None

        if value is None:
            return None
        if isinstance(value, bool):
            value = 1 if value else 0
        if data_type == "CATEGORICAL":
            typed_val: float | int | str = str(value)
        elif data_type == "BOOLEAN":
            typed_val = int(value)
        else:
            typed_val = float(value)

        if score_id is None and name == "failure_taxonomy" and trace_id:
            score_id = f"ft_{trace_id}"
        return typed_val, data_type, comment, score_id

    def score_turn(
        self,
        trace: Any,
        *,
        scores: Mapping[str, Any],
    ) -> None:
        """向当前 Trace 上报标准化在线质量/SLA/护栏评分，填充 Langfuse Scores 与 Dashboard。"""
        if not self._enabled or isinstance(trace, _NoopSpan) or not scores:
            return
        trace_id = getattr(trace, "trace_id", None)
        for name, spec in scores.items():
            parsed = self._coerce_score_spec(name, spec, trace_id=trace_id)
            if parsed is None:
                continue
            typed_val, data_type, comment, score_id = parsed
            extra: dict[str, Any] = {}
            if score_id:
                extra["score_id"] = score_id
            try:
                if hasattr(trace, "score_trace"):
                    trace.score_trace(
                        name=name,
                        value=typed_val,
                        data_type=data_type,  # type: ignore[arg-type]
                        comment=comment,
                        **extra,
                    )
                elif (
                    self._client is not None
                    and hasattr(self._client, "create_score")
                    and trace_id
                ):
                    self._client.create_score(
                        trace_id=trace_id,
                        name=name,
                        value=typed_val,
                        data_type=data_type,  # type: ignore[arg-type]
                        comment=comment,
                        **extra,
                    )
            except Exception as exc:
                logger.warning("Langfuse score_turn error (name={}): {}", name, exc)

    def score_trace_by_id(
        self,
        trace_id: str,
        *,
        session_id: str | None = None,
        scores: Mapping[str, Any],
    ) -> None:
        """按 trace_id 异步或跨轮回溯打分(Langfuse API 规定 traceId 与 sessionId 二选一，不能同传)。"""
        if not self._enabled or self._client is None or not scores:
            return
        if not hasattr(self._client, "create_score"):
            return
        clean_trace_id = str(trace_id or "").strip()
        if clean_trace_id:
            from Mojing.api.request_link import normalize_trace_id

            clean_trace_id = normalize_trace_id(clean_trace_id) or clean_trace_id
        clean_session_id = (
            _sanitize_langfuse_id(session_id) if not clean_trace_id else None
        )
        if not clean_trace_id and not clean_session_id:
            return
        for name, spec in scores.items():
            parsed = self._coerce_score_spec(
                name, spec, trace_id=clean_trace_id or None
            )
            if parsed is None:
                continue
            typed_val, data_type, comment, score_id = parsed
            extra: dict[str, Any] = {}
            if score_id:
                extra["score_id"] = score_id
            target_kwargs: dict[str, Any] = {}
            if clean_trace_id:
                target_kwargs["trace_id"] = clean_trace_id
            elif clean_session_id:
                target_kwargs["session_id"] = clean_session_id
            try:
                self._client.create_score(
                    **target_kwargs,
                    name=name,
                    value=typed_val,
                    data_type=data_type,  # type: ignore[arg-type]
                    comment=comment,
                    **extra,
                )
            except Exception as exc:
                logger.warning(
                    "Langfuse score_trace_by_id error (trace_id={}, name={}): {}",
                    trace_id,
                    name,
                    exc,
                )

    def finish_trace(
        self,
        trace: Any,
        *,
        output_text: str,
        error: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """幂等地完成 Trace 收集并更新最终输出，防止重复 end() 告警。"""
        if not self._enabled or isinstance(trace, _NoopSpan):
            return
        if getattr(trace, "_mojing_ended", False):
            return
        try:
            update_kwargs: dict[str, Any] = {"output": output_text}
            if metadata:
                update_kwargs["metadata"] = metadata
            if error:
                update_kwargs["status_message"] = error
                update_kwargs["level"] = "ERROR"
            if hasattr(trace, "update"):
                trace.update(**update_kwargs)
            if hasattr(trace, "end"):
                trace.end()
            try:
                trace._mojing_ended = True
            except Exception as exc:
                logger.debug("Langfuse _mojing_ended flag set skipped: {}", exc)
        except Exception as e:
            logger.warning("Langfuse finish_trace error: {}", e)

    def flush(self) -> None:
        """刷新后台上报队列。"""
        if self._enabled and self._client is not None:
            try:
                self._client.flush()
            except Exception as exc:
                logger.debug("Langfuse flush skipped: {}", exc)


def get_telemetry() -> MojingTelemetry:
    return MojingTelemetry.get_instance()
