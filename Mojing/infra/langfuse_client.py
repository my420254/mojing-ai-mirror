"""
Mojing Agent Langfuse 可观测性与全链路分布式 Trace 追踪系统。

功能定位：
1. 生产级 LLM 可观测性支持：接入 Langfuse（云端 SaaS 或私有化部署）；
2. 零侵入与优雅降级：若未配置 LANGFUSE_PUBLIC_KEY，则自动转为 No-op 桩，不产生任何性能惩罚与报错；
3. 追踪全维度生命周期：
   - Trace：端到端对话（包含 session_id, user_id, message, prompt_surface）；
   - Router Span：四路意图路由分流决策与微秒延迟；
   - LLM Generation：各路模型（Mini / Lite / Pro）调用耗时、TTFT、Token 计数与显存缓存率；
   - Tool Span：工具执行入参、出参与运行时耗时。
"""

from __future__ import annotations

import os
from typing import Any
from loguru import logger

try:
    from langfuse import Langfuse
    _LANGFUSE_AVAILABLE = True
except ImportError:
    Langfuse = None  # type: ignore
    _LANGFUSE_AVAILABLE = False


class _NoopSpan:
    def span(self, *args, **kwargs) -> "_NoopSpan":
        return self

    def generation(self, *args, **kwargs) -> "_NoopSpan":
        return self

    def end(self, *args, **kwargs) -> None:
        pass

    def update(self, *args, **kwargs) -> None:
        pass


class _NoopTrace(_NoopSpan):
    def update(self, *args, **kwargs) -> None:
        pass


class MojingTelemetry:
    """Langfuse 遥测门面（Facade），支持配置自适应与全链路埋点。"""

    _instance: MojingTelemetry | None = None
    _client: Any = None
    _enabled: bool = False

    def __init__(self) -> None:
        public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
        secret_key = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
        host = (
            os.getenv("LANGFUSE_HOST", "").strip()
            or os.getenv("LANGFUSE_BASE_URL", "").strip()
            or "https://cloud.langfuse.com"
        )

        if _LANGFUSE_AVAILABLE and public_key and secret_key:
            try:
                self._client = Langfuse(
                    public_key=public_key,
                    secret_key=secret_key,
                    host=host,
                )
                self._enabled = True
                logger.info("🔭 Langfuse 分布式 Trace 遥测已就绪: host={}", host)
            except Exception as e:
                logger.warning("⚠️ Langfuse 初始化失败，降级为 No-op: {}", e)
                self._enabled = False
        else:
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

    @property
    def is_enabled(self) -> bool:
        return self._enabled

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
        """开始一次对话 Trace。"""
        if not self._enabled:
            return _NoopTrace()

        meta = metadata or {}
        meta["prompt_surface"] = prompt_surface
        all_tags = ["mojing_agent", prompt_surface]
        if tags:
            all_tags.extend(tags)

        try:
            if hasattr(self._client, "start_observation"):
                root = self._client.start_observation(
                    name="dialogue_turn",
                    input=input_text,
                    metadata=meta,
                )
                try:
                    from langfuse._client.attributes import LangfuseOtelSpanAttributes
                    if hasattr(root, "_otel_span"):
                        if user_id:
                            root._otel_span.set_attribute(LangfuseOtelSpanAttributes.TRACE_USER_ID, user_id)
                        if session_id:
                            root._otel_span.set_attribute(LangfuseOtelSpanAttributes.TRACE_SESSION_ID, session_id)
                        if all_tags:
                            root._otel_span.set_attribute(LangfuseOtelSpanAttributes.TRACE_TAGS, all_tags)
                except Exception:
                    pass
                return root
            elif hasattr(self._client, "trace"):
                return self._client.trace(
                    id=trace_id,
                    name="dialogue_turn",
                    user_id=user_id,
                    session_id=session_id,
                    input=input_text,
                    tags=all_tags,
                    metadata=meta,
                )
            return _NoopTrace()
        except Exception as e:
            logger.warning("Langfuse start_trace error: {}", e)
            return _NoopTrace()

    def trace_router_span(self, trace: Any, *, lane: str, duration_ms: float) -> None:
        """记录意图路由分流决策。"""
        if not self._enabled or isinstance(trace, _NoopSpan):
            return
        try:
            if hasattr(trace, "start_observation"):
                span = trace.start_observation(
                    name="intent_router",
                    as_type="span",
                    input={"lane": lane},
                    metadata={"lane": lane, "decision_duration_ms": duration_ms},
                )
                span.update(output={"decision": lane})
                span.end()
            elif hasattr(trace, "span"):
                trace.span(
                    name="intent_router",
                    metadata={"lane": lane, "decision_duration_ms": duration_ms},
                    input={"lane": lane},
                    output={"decision": lane},
                )
        except Exception as e:
            logger.warning("Langfuse trace_router error: {}", e)

    def trace_generation(
        self,
        trace: Any,
        *,
        name: str,
        model: str,
        prompt: Any,
        completion: str,
        usage: dict[str, int] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """记录大模型单次生成（包含 TTFT、Token 统计与缓存命中）。"""
        if not self._enabled or isinstance(trace, _NoopSpan):
            return
        try:
            if hasattr(trace, "start_observation"):
                gen = trace.start_observation(
                    name=name,
                    as_type="generation",
                    model=model,
                    input=prompt,
                    metadata=metadata or {},
                )
                gen.update(output=completion, usage_details=usage)
                gen.end()
            elif hasattr(trace, "generation"):
                trace.generation(
                    name=name,
                    model=model,
                    input=prompt,
                    output=completion,
                    usage=usage,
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
    ) -> None:
        """记录工具执行。"""
        if not self._enabled or isinstance(trace, _NoopSpan):
            return
        try:
            meta = {}
            if duration_ms is not None:
                meta["duration_ms"] = duration_ms
            if hasattr(trace, "start_observation"):
                tool = trace.start_observation(
                    name=f"tool:{tool_name}",
                    as_type="tool",
                    input=arguments or {},
                    metadata=meta,
                )
                tool.update(output=str(result)[:1000])
                tool.end()
            elif hasattr(trace, "span"):
                trace.span(
                    name=f"tool:{tool_name}",
                    input=arguments or {},
                    output=str(result)[:1000],
                    metadata=meta,
                )
        except Exception as e:
            logger.warning("Langfuse trace_tool_call error: {}", e)

    def finish_trace(self, trace: Any, *, output_text: str, error: str | None = None) -> None:
        """完成 Trace 收集并更新最终输出。"""
        if not self._enabled or isinstance(trace, _NoopSpan):
            return
        try:
            update_kwargs: dict[str, Any] = {"output": output_text}
            if error:
                update_kwargs["status_message"] = error
                update_kwargs["level"] = "ERROR"
            trace.update(**update_kwargs)
            if hasattr(trace, "end"):
                trace.end()
        except Exception as e:
            logger.warning("Langfuse finish_trace error: {}", e)

    def flush(self) -> None:
        """刷新后台上报队列。"""
        if self._enabled and self._client is not None:
            try:
                self._client.flush()
            except Exception:
                pass


def get_telemetry() -> MojingTelemetry:
    return MojingTelemetry.get_instance()
