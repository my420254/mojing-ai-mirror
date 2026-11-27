"""火山方舟(Volcengine Ark)Responses API 直连异步模型适配器。

直接基于自研 'LLMProvider' 对接火山引擎原生 Responses API，剥离中间适配冗余同时完整保留生产级优化：
  - 三级 'previous_response_id' 显式前缀缓存(L1 锁保护内存字典 -> L2 PG 持久库 -> L3 无锁 API 预热)；
  - 通过 'x-session-affinity' 请求头与 'prompt_cache_key' 增强算力节点路由亲和性；
  - 对工具 Schema 内联展开局部 '$defs/$ref' 并剔除方舟不支持字段，防止网关校验报错；
  - 'tenacity' 首字前指数退避重试，以及主模型熔断故障时的备用 Lite 模型平滑降级；
  - 流式 '<think>...</think>' 思考过程实时状态机剥离。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from loguru import logger
from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    InternalServerError,
    RateLimitError,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import ConfigDict
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from Mojing.infra.circuit_breaker import CircuitBreaker, CircuitBreakerOpenException
from Mojing.infra.pii_redactor import (
    sanitize_outbound_image_url,
    sanitize_outbound_json_str,
    sanitize_outbound_text,
)
from Mojing.llm.base import LLMProvider
from Mojing.llm.messages import (
    AssistantMessage,
    AssistantMessageChunk,
    Message,
    SystemMessage,
    ToolCallChunk,
    ToolCallDict,
    ToolResultMessage,
    UserMessage,
)
from Mojing.tools.base import BaseTool, convert_to_openai_tool

_RETRYABLE_ERRORS = (
    APIConnectionError,
    APITimeoutError,
    InternalServerError,
    RateLimitError,
    TimeoutError,
    ConnectionError,
)
_DROPPED_SCHEMA_KEYS = frozenset(
    {
        "$schema",
        "additionalProperties",
        "default",
        "maxItems",
        "maxLength",
        "minItems",
        "minLength",
        "nullable",
        "pattern",
        "title",
    }
)


@dataclass(slots=True)
class VolcengineConfig:
    """VolcengineChatModel 运行参数、前缀缓存与重试配置。"""

    model: str
    api_key: str
    api_base: str | None = "https://ark.cn-beijing.volces.com/api/v3"
    max_tokens: int = 4096
    temperature: float = 0.3
    thinking: bool = False
    timeout: float = 60.0
    prefix_cache: bool = True
    prefix_cache_ttl_s: int = 3600
    prefix_cache_lane: str = "default"
    prompt_cache_key: str = ""
    session_affinity_id: str = ""
    extra_headers: dict[str, str] = field(default_factory=dict)
    max_retries: int = 2
    retry_base_delay_s: float = 0.4
    retry_max_delay_s: float = 3.0

    def __post_init__(self) -> None:
        if not self.api_base or not str(self.api_base).strip():
            self.api_base = "https://ark.cn-beijing.volces.com/api/v3"
        else:
            self.api_base = str(self.api_base).strip()


@dataclass(slots=True)
class PrefixCacheEntry:
    """火山方舟服务端已缓存的稳定前缀锚点(保存 response_id、内容哈希与过期时间)。"""

    response_id: str
    created_at: float
    expire_at: float
    prefix_hash: str


class _ThinkTagFilter:
    """流式输出期剥离 '<think>...</think>' 思考过程标签的增量状态机。"""

    def __init__(self) -> None:
        self._in_think = False
        self._buf = ""

    def process(self, delta: str) -> str:
        if not delta:
            return ""
        self._buf += delta
        out: list[str] = []
        while self._buf:
            if self._in_think:
                end = self._buf.find("</think>")
                if end == -1:
                    if len(self._buf) > 16:
                        self._buf = self._buf[-8:]
                    break
                self._buf = self._buf[end + len("</think>") :]
                self._in_think = False
            else:
                start = self._buf.find("<think>")
                if start == -1:
                    keep = 0
                    for i in range(1, min(len("<think>"), len(self._buf)) + 1):
                        if "<think>".startswith(self._buf[-i:]):
                            keep = i
                    emit = self._buf[: len(self._buf) - keep] if keep else self._buf
                    if emit:
                        out.append(emit)
                    self._buf = self._buf[len(self._buf) - keep :] if keep else ""
                    break
                if start > 0:
                    out.append(self._buf[:start])
                self._buf = self._buf[start + len("<think>") :]
                self._in_think = True
        return "".join(out)

    def flush(self) -> str:
        if self._in_think:
            self._buf = ""
            return ""
        rem = self._buf
        self._buf = ""
        return rem


def _inline_local_refs(
    node: Any, root: dict[str, Any], seen: frozenset[str] | None = None
) -> Any:
    if isinstance(node, list):
        return [_inline_local_refs(item, root, seen) for item in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        name = ref[len("#/$defs/") :]
        seen_next = (seen or frozenset()) | {name}
        if name not in (seen or frozenset()):
            target = (root.get("$defs") or {}).get(name)
            if isinstance(target, dict):
                merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
                return _inline_local_refs(merged, root, seen_next)
    return {
        k: _inline_local_refs(v, root, seen) for k, v in node.items() if k != "$defs"
    }


def _sanitize_schema(schema: Any) -> Any:
    if isinstance(schema, (dict, list)):
        schema = _inline_local_refs(schema, schema if isinstance(schema, dict) else {})
    if isinstance(schema, list):
        return [_sanitize_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    cleaned = {
        k: _sanitize_schema(v)
        for k, v in schema.items()
        if k not in _DROPPED_SCHEMA_KEYS and k != "$ref"
    }
    if cleaned.get("type") == "object" and "properties" not in cleaned:
        cleaned["properties"] = {}
    return cleaned


def _convert_openai_tools_to_responses(
    tools: Sequence[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    out: list[dict[str, Any]] = []
    for tool in tools:
        if "function" in tool:
            fn = tool.get("function") or {}
            out.append(
                {
                    "type": "function",
                    "name": fn.get("name"),
                    "description": fn.get("description") or "",
                    "parameters": _sanitize_schema(fn.get("parameters") or {}),
                    "strict": False,
                }
            )
        elif tool.get("type") == "function" and tool.get("name"):
            out.append(
                {
                    "type": "function",
                    "name": tool.get("name"),
                    "description": tool.get("description") or "",
                    "parameters": _sanitize_schema(tool.get("parameters") or {}),
                    "strict": False,
                }
            )
    return out or None


def _lc_content_to_responses_content(content: Any) -> str | list[dict[str, Any]]:
    if isinstance(content, str):
        return sanitize_outbound_text(content)
    if not isinstance(content, list):
        return sanitize_outbound_text(str(content or ""))
    parts: list[dict[str, Any]] = []
    for item in content:
        if isinstance(item, str):
            if item:
                parts.append(
                    {"type": "input_text", "text": sanitize_outbound_text(item)}
                )
            continue
        if not isinstance(item, dict):
            continue
        itype = str(item.get("type") or "")
        if itype in {"text", "input_text"}:
            parts.append(
                {
                    "type": "input_text",
                    "text": sanitize_outbound_text(str(item.get("text") or "")),
                }
            )
        elif itype in {"image_url", "input_image"}:
            url_val = item.get("image_url")
            if isinstance(url_val, dict):
                url = str(url_val.get("url") or "")
            else:
                url = str(url_val or item.get("url") or "")
            if url:
                parts.append(
                    {
                        "type": "input_image",
                        "image_url": sanitize_outbound_image_url(url),
                    }
                )
    return parts if parts else ""


def messages_to_responses_input(
    messages: Sequence[Message],
) -> list[dict[str, Any]]:
    """将内部统一消息列表直接转换为火山方舟 Responses API 所需的 'input' 条目列表并执行出域脱敏。"""
    items: list[dict[str, Any]] = []
    for msg in messages:
        if isinstance(msg, SystemMessage):
            text = sanitize_outbound_text(str(msg.content or ""))
            if text:
                items.append({"type": "message", "role": "system", "content": text})
        elif isinstance(msg, UserMessage):
            items.append(
                {
                    "type": "message",
                    "role": "user",
                    "content": _lc_content_to_responses_content(msg.content),
                }
            )
        elif isinstance(msg, AssistantMessage):
            text = sanitize_outbound_text(str(msg.content or ""))
            if text:
                items.append({"type": "message", "role": "assistant", "content": text})
            for tc in msg.tool_calls or []:
                args = tc.get("args", {})
                args_str = (
                    args
                    if isinstance(args, str)
                    else json.dumps(args, ensure_ascii=False)
                )
                items.append(
                    {
                        "type": "function_call",
                        "call_id": str(tc.get("id") or ""),
                        "name": str(tc.get("name") or ""),
                        "arguments": sanitize_outbound_json_str(args_str),
                    }
                )
        elif isinstance(msg, ToolResultMessage):
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": str(msg.tool_call_id or ""),
                    "output": sanitize_outbound_json_str(str(msg.content or "")),
                }
            )
    return items


async def _refresh_responses_input_images(
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """刷新临近过期的私有图片临时签名链接，并在纯文本多轮对话中将更早轮次图片降级为文本占位。"""
    if not any(isinstance(item.get("content"), list) for item in items):
        return items

    from Mojing.services.image_download import (
        fresh_download_url,
        needs_fresh_download_url,
    )

    last_user_idx = -1
    for idx, item in enumerate(items):
        if item.get("role") == "user":
            last_user_idx = idx

    current_has_image = False
    if last_user_idx >= 0:
        last_content = items[last_user_idx].get("content")
        if isinstance(last_content, list):
            current_has_image = any(
                isinstance(p, dict) and p.get("type") == "input_image"
                for p in last_content
            )

    for idx, item in enumerate(items):
        content = item.get("content")
        if not isinstance(content, list):
            continue
        new_parts: list[dict[str, Any]] = []
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "input_image":
                new_parts.append(part)
                continue
            if idx < last_user_idx and not current_has_image:
                new_parts.append({"type": "input_text", "text": "[历史图片]"})
                continue
            url = str(part.get("image_url") or "").strip()
            if not url or not needs_fresh_download_url(url):
                new_parts.append(part)
                continue
            try:
                fresh = await fresh_download_url(url)
                new_parts.append({**part, "image_url": fresh})
            except Exception as exc:
                logger.warning("Failed to refresh input_image (idx={}): {}", idx, exc)
                if idx < last_user_idx:
                    new_parts.append({"type": "input_text", "text": "[历史图片已过期]"})
                else:
                    new_parts.append(part)
        item["content"] = new_parts
    return items


def _llm_trace_headers() -> dict[str, str]:
    """提取当前请求协程绑定的全链路追踪请求头(无追踪 ID 时返回空字典)。"""
    from Mojing.runtime.telemetry import get_llm_call_headers

    try:
        headers = get_llm_call_headers()
    except Exception:
        return {}
    return {str(key): str(value) for key, value in dict(headers or {}).items() if value}


def _extract_message_preview(content: Any, limit: int = 300) -> str:
    if isinstance(content, str):
        return sanitize_outbound_text(content)[:limit]
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str) and item:
                parts.append(item)
            elif isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
            elif isinstance(item, dict) and item.get("type") in (
                "image_url",
                "input_image",
            ):
                parts.append("[image]")
        return sanitize_outbound_text(" ".join(parts))[:limit]
    return sanitize_outbound_text(str(content or ""))[:limit]


def _summarize_messages_for_trace(
    messages: Sequence[Message],
    *,
    visible_tools: Sequence[Any] | None = None,
) -> dict[str, Any]:
    """构造可观测性全景输入载荷：完整保留静态提示词（含版本 hash）、动态上下文、消息序列与本轮可见工具，仅脱敏身份凭证与密钥。"""
    import hashlib

    from Mojing.infra.pii_redactor import (
        redact_for_observability,
        sanitize_observability_value,
    )

    last_user_idx = -1
    last_user = ""
    system_chars = 0
    static_parts: list[str] = []
    dynamic_tail_parts: list[str] = []
    serialized_messages: list[dict[str, Any]] = []

    for idx, msg in enumerate(messages):
        role = type(msg).__name__.removesuffix("Message").lower()
        if isinstance(msg, SystemMessage):
            raw_sys = str(msg.content or "")
            system_chars += len(raw_sys)
            scope = str(
                (getattr(msg, "additional_kwargs", None) or {}).get("cache_scope") or ""
            )
            redacted_sys = redact_for_observability(raw_sys)
            if scope == "dynamic_tail" or (
                not scope and len(raw_sys) < 6000 and idx > 0
            ):
                dynamic_tail_parts.append(redacted_sys)
            else:
                static_parts.append(redacted_sys)
            serialized_messages.append({"role": "system", "scope": scope or "static", "content": redacted_sys})
        elif isinstance(msg, UserMessage):
            last_user_idx = idx
            redacted_user = sanitize_observability_value(msg.content)
            last_user = redacted_user if isinstance(redacted_user, str) else json.dumps(redacted_user, ensure_ascii=False)
            serialized_messages.append({"role": "user", "content": redacted_user})
        elif isinstance(msg, ToolResultMessage):
            serialized_messages.append(
                {
                    "role": "tool",
                    "name": str(getattr(msg, "name", "") or "tool"),
                    "content": redact_for_observability(str(msg.content or "")),
                }
            )
        else:
            entry: dict[str, Any] = {
                "role": role,
                "content": sanitize_observability_value(msg.content),
            }
            tcs = getattr(msg, "tool_calls", None)
            if tcs:
                entry["tool_calls"] = sanitize_observability_value(
                    [
                        {
                            "name": getattr(tc, "name", None) or (tc.get("name") if isinstance(tc, dict) else ""),
                            "args": getattr(tc, "args", None) if not isinstance(tc, dict) else tc.get("args"),
                        }
                        for tc in tcs
                    ]
                )
            serialized_messages.append(entry)

    current_turn_tool_results: list[dict[str, str]] = []
    if last_user_idx >= 0:
        for msg in messages[last_user_idx + 1 :]:
            if isinstance(msg, ToolResultMessage):
                current_turn_tool_results.append(
                    {
                        "tool": str(getattr(msg, "name", "") or "tool"),
                        "content": redact_for_observability(str(msg.content or "")),
                    }
                )

    static_full = "\n---\n".join(static_parts)
    static_version = (
        hashlib.sha256(static_full.encode("utf-8")).hexdigest()[:12]
        if static_full
        else ""
    )
    tool_names: list[str] = []
    for item in visible_tools or ():
        if isinstance(item, dict):
            fn = item.get("function") if isinstance(item.get("function"), dict) else {}
            name = str(fn.get("name") or item.get("name") or "").strip()
        else:
            name = str(getattr(item, "name", "") or "").strip()
        if name:
            tool_names.append(name)

    summary: dict[str, Any] = {
        "message_count": len(messages),
        "system_prompt_chars": system_chars,
        "static_system_prompt": static_full,
        "static_prompt_version": static_version,
        "dynamic_context": "\n---\n".join(dynamic_tail_parts),
        "messages": serialized_messages,
        "visible_tools": tool_names,
    }
    if last_user:
        summary["last_user_message"] = last_user
    if current_turn_tool_results:
        summary["current_turn_tool_results"] = current_turn_tool_results
    return summary


class VolcengineChatModel(LLMProvider):
    """直接对接火山方舟 Responses API 的异步模型实现(含三层前缀缓存、重试、降级与熔断保护)。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    config: VolcengineConfig
    cache_repo: Any = None
    fallback_model: VolcengineChatModel | None = None
    bound_tools: list[dict[str, Any]] | None = None
    tool_choice: str | None = None

    _client: AsyncOpenAI = None  # type: ignore[assignment]
    _http_client: httpx.AsyncClient | None = None
    _prefix_cache: dict[str, PrefixCacheEntry] = None  # type: ignore[assignment]
    _prefix_lock: asyncio.Lock = None  # type: ignore[assignment]
    _inflight_prefix_warmups: dict[str, asyncio.Task[PrefixCacheEntry | None]] = None  # type: ignore[assignment]
    _bg_tasks: set[asyncio.Task[Any]] = None  # type: ignore[assignment]
    _affinity: str = ""
    _last_usage: dict[str, Any] = None  # type: ignore[assignment]
    _circuit_breaker: CircuitBreaker = None  # type: ignore[assignment]

    @staticmethod
    def _sanitize_schema(schema: Any) -> Any:
        return _sanitize_schema(schema)

    def model_post_init(self, __context: Any) -> None:
        super().model_post_init(__context)
        headers = dict(self.config.extra_headers)
        affinity = (
            self.config.prompt_cache_key
            or self.config.session_affinity_id
            or f"mojing-{self.config.prefix_cache_lane}-{self.config.model}"
        )
        headers.setdefault("x-session-affinity", affinity)
        self._affinity = affinity
        trust_env = os.getenv("MOJING_LLM_TRUST_ENV", "0").strip() == "1"
        self._http_client = httpx.AsyncClient(
            trust_env=trust_env,
            timeout=httpx.Timeout(60.0, connect=10.0),
            limits=httpx.Limits(
                max_keepalive_connections=20,
                max_connections=50,
                keepalive_expiry=300.0,
            ),
        )
        self._client = AsyncOpenAI(
            api_key=self.config.api_key,
            base_url=self.config.api_base,
            default_headers=headers,
            http_client=self._http_client,
        )
        self._prefix_cache = {}
        self._prefix_lock = asyncio.Lock()
        self._inflight_prefix_warmups = {}
        self._bg_tasks = set()
        self._last_usage = {}
        self._circuit_breaker = CircuitBreaker(
            name=f"volcengine:{self.config.model}",
            failure_threshold=5,
            recovery_timeout_s=30.0,
        )

    @property
    def _llm_type(self) -> str:
        return "volcengine-responses"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {
            "model": self.config.model,
            "api_base": self.config.api_base,
            "prefix_cache": self.config.prefix_cache,
            "thinking": self.config.thinking,
        }

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> VolcengineChatModel:
        del kwargs
        formatted = [
            t
            if isinstance(t, dict) and ("function" in t or t.get("type") == "function")
            else (
                t.to_openai_schema()
                if hasattr(t, "to_openai_schema")
                else convert_to_openai_tool(t)
            )
            for t in tools
        ]
        clone = self.model_copy(
            update={"bound_tools": formatted, "tool_choice": tool_choice}
        )
        clone._client = self._client
        clone._http_client = self._http_client
        clone._prefix_cache = self._prefix_cache
        clone._prefix_lock = self._prefix_lock
        clone._inflight_prefix_warmups = self._inflight_prefix_warmups
        clone._affinity = self._affinity
        clone._last_usage = self._last_usage
        return clone

    @staticmethod
    def _hash(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _hash_json(value: Any) -> str:
        return hashlib.sha256(
            json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _extract_prompt_parts(
        messages: Sequence[Message],
        default_lane: str,
    ) -> tuple[str, str, str, str, list[Message]]:
        """将带缓存控制标注的 'stable_prefix' 系统消息与动态尾部 'tail_messages' 彻底分离。"""
        lane = default_lane
        tenant_key = ""
        session_key = ""
        stable_parts: list[str] = []
        tail_messages: list[Message] = []

        for msg in messages:
            if isinstance(msg, SystemMessage):
                meta = msg.additional_kwargs or {}
                if meta.get("lane"):
                    lane = str(meta["lane"])
                if meta.get("tenant_key"):
                    tenant_key = str(meta["tenant_key"])
                if meta.get("session_key"):
                    session_key = str(meta["session_key"])
                if meta.get("cache_scope") == "stable_prefix":
                    text = str(msg.content or "")
                    if text:
                        stable_parts.append(text)
                    continue
            tail_messages.append(msg)

        return lane, tenant_key, session_key, "\n\n".join(stable_parts), tail_messages

    def _thinking_mode_label(self) -> str:
        if self.config.thinking:
            return "enabled"
        if str(self.config.model or "").startswith("doubao-seed-2-0-"):
            return "minimal"
        return "disabled"

    def _reasoning_kwargs(self) -> dict[str, Any]:
        if not self.config.thinking and str(self.config.model or "").startswith(
            "doubao-seed-2-0-"
        ):
            return {"reasoning": {"effort": "minimal"}}
        return {}

    def _build_extra_body(
        self, *, cache_prefix: bool, cache_enabled: bool
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "thinking": {"type": "enabled" if self.config.thinking else "disabled"},
        }
        if cache_enabled:
            caching: dict[str, Any] = {"type": "enabled"}
            if cache_prefix:
                caching["prefix"] = True
            body["caching"] = caching
        return body

    def _prefix_cache_keys(
        self,
        *,
        lane: str,
        tenant_key: str,
        session_key: str,
        prefix_hash: str,
        tool_hash: str,
    ) -> tuple[str, str, str]:
        mode_label = self._thinking_mode_label()
        cache_key = "::".join(
            [
                lane,
                tenant_key,
                session_key,
                self.config.model,
                prefix_hash,
                tool_hash,
                mode_label,
            ]
        )
        shared_key = "::".join(
            [
                lane,
                "__mojing_stable_prompt__",
                "__shared__",
                self.config.model,
                prefix_hash,
                tool_hash,
                mode_label,
            ]
        )
        prompt_cache_key = (
            self.config.prompt_cache_key
            or f"mojing:{lane}:{self.config.model}:{prefix_hash[:12]}:{tool_hash[:12]}"
        )
        return cache_key, shared_key, prompt_cache_key

    async def _lookup_prefix_cache(
        self,
        *,
        lane: str,
        tenant_key: str,
        session_key: str,
        prefix_hash: str,
        tool_hash: str,
    ) -> PrefixCacheEntry | None:
        if not self.config.prefix_cache:
            return None

        from Mojing.infra.llm_obs import observe_prefix_cache

        cache_key, shared_key, _ = self._prefix_cache_keys(
            lane=lane,
            tenant_key=tenant_key,
            session_key=session_key,
            prefix_hash=prefix_hash,
            tool_hash=tool_hash,
        )
        now = time.time()
        async with self._prefix_lock:
            entry = self._prefix_cache.get(cache_key) or self._prefix_cache.get(
                shared_key
            )
            if entry and entry.expire_at > now and entry.prefix_hash == prefix_hash:
                observe_prefix_cache(lane, "hit_l1")
                return entry

        repo = self.cache_repo
        if repo is not None and hasattr(repo, "get_prefix_cache"):
            thinking_type = self._thinking_mode_label()
            candidates = [(tenant_key, session_key)]
            if (tenant_key, session_key) != ("__mojing_stable_prompt__", "__shared__"):
                candidates.append(("__mojing_stable_prompt__", "__shared__"))
            for cand_tenant, cand_session in candidates:
                try:
                    record = await repo.get_prefix_cache(
                        provider="volcengine",
                        lane=lane,
                        tenant_key=cand_tenant,
                        session_key=cand_session,
                        model=self.config.model,
                        thinking_type=thinking_type,
                        prompt_fingerprint=prefix_hash,
                        tools_fingerprint=tool_hash,
                    )
                except Exception as exc:
                    logger.warning("prefix cache DB lookup failed: {}", exc)
                    record = None
                if record is not None and getattr(record, "response_id", None):
                    rec_expire = (
                        float(record.expire_at)
                        if record.expire_at is not None
                        else 0.0
                    )
                    if rec_expire > now:
                        entry = PrefixCacheEntry(
                            response_id=record.response_id,
                            created_at=now,
                            expire_at=rec_expire,
                            prefix_hash=prefix_hash,
                        )
                        async with self._prefix_lock:
                            self._prefix_cache[cache_key] = entry
                            if (cand_tenant, cand_session) == (
                                "__mojing_stable_prompt__",
                                "__shared__",
                            ):
                                self._prefix_cache[shared_key] = entry
                        observe_prefix_cache(lane, "hit_l2")
                        return entry

        return None

    async def _create_and_store_prefix_cache(
        self,
        *,
        lane: str,
        tenant_key: str,
        session_key: str,
        stable_prefix: str,
        tools: list[dict[str, Any]] | None,
        prefix_hash: str,
        tool_hash: str,
    ) -> PrefixCacheEntry:
        from Mojing.infra.pii_redactor import sanitize_outbound_text

        cache_key, shared_key, prompt_cache_key = self._prefix_cache_keys(
            lane=lane,
            tenant_key=tenant_key,
            session_key=session_key,
            prefix_hash=prefix_hash,
            tool_hash=tool_hash,
        )
        create_kwargs: dict[str, Any] = {
            "model": self.config.model,
            "input": [
                {
                    "type": "message",
                    "role": "system",
                    "content": sanitize_outbound_text(stable_prefix),
                }
            ],
            "tools": tools,
            "extra_body": self._build_extra_body(cache_prefix=True, cache_enabled=True),
            **self._reasoning_kwargs(),
        }
        if prompt_cache_key:
            create_kwargs["prompt_cache_key"] = prompt_cache_key
        trace_headers = _llm_trace_headers()
        if trace_headers:
            create_kwargs["extra_headers"] = trace_headers

        response = await self._client.responses.create(**create_kwargs)
        response_id = getattr(response, "id", None)
        if not isinstance(response_id, str) or not response_id:
            raise RuntimeError(
                "Volcengine prefix cache creation returned no response_id"
            )

        now = time.time()
        expire_at = float(now + self.config.prefix_cache_ttl_s)
        entry = PrefixCacheEntry(
            response_id=response_id,
            created_at=now,
            expire_at=expire_at,
            prefix_hash=prefix_hash,
        )
        async with self._prefix_lock:
            self._prefix_cache[cache_key] = entry
            if (tenant_key, session_key) == ("__mojing_stable_prompt__", "__shared__"):
                self._prefix_cache[shared_key] = entry

        repo = self.cache_repo
        if repo is not None:
            thinking_type = self._thinking_mode_label()
            try:
                if hasattr(repo, "upsert_prefix_cache"):
                    await repo.upsert_prefix_cache(
                        provider="volcengine",
                        lane=lane,
                        tenant_key=tenant_key,
                        session_key=session_key,
                        model=self.config.model,
                        thinking_type=thinking_type,
                        prompt_fingerprint=prefix_hash,
                        tools_fingerprint=tool_hash,
                        response_id=response_id,
                        expire_at=int(expire_at),
                    )
                elif hasattr(repo, "save_prefix_cache"):
                    await repo.save_prefix_cache(
                        provider="volcengine",
                        lane=lane,
                        tenant_key=tenant_key,
                        session_key=session_key,
                        model=self.config.model,
                        thinking_type=thinking_type,
                        prompt_fingerprint=prefix_hash,
                        tools_fingerprint=tool_hash,
                        response_id=response_id,
                        expire_at=expire_at,
                    )
            except Exception as exc:
                logger.warning("prefix cache DB save failed: {}", exc)

        return entry

    async def _ensure_singleflight_prefix_warmup(
        self,
        *,
        dedupe_key: str,
        lane: str,
        tenant_key: str,
        session_key: str,
        stable_prefix: str,
        tools: list[dict[str, Any]] | None,
        prefix_hash: str,
        tool_hash: str,
    ) -> PrefixCacheEntry:
        async with self._prefix_lock:
            inflight = self._inflight_prefix_warmups.get(dedupe_key)
            if inflight is None or inflight.done():
                inflight = asyncio.create_task(
                    self._create_and_store_prefix_cache(
                        lane=lane,
                        tenant_key=tenant_key,
                        session_key=session_key,
                        stable_prefix=stable_prefix,
                        tools=tools,
                        prefix_hash=prefix_hash,
                        tool_hash=tool_hash,
                    )
                )

                def _cleanup(_t: asyncio.Task[Any], key: str = dedupe_key) -> None:
                    self._inflight_prefix_warmups.pop(key, None)

                inflight.add_done_callback(_cleanup)
                self._inflight_prefix_warmups[dedupe_key] = inflight
        return await asyncio.shield(inflight)

    def _schedule_background_prefix_warmup(
        self,
        *,
        lane: str,
        stable_prefix: str,
        tools: list[dict[str, Any]] | None,
        prefix_hash: str,
        tool_hash: str,
    ) -> None:
        _, shared_key, _ = self._prefix_cache_keys(
            lane=lane,
            tenant_key="__mojing_stable_prompt__",
            session_key="__shared__",
            prefix_hash=prefix_hash,
            tool_hash=tool_hash,
        )
        if shared_key in self._inflight_prefix_warmups:
            return

        async def _bg() -> None:
            try:
                await self._ensure_singleflight_prefix_warmup(
                    dedupe_key=shared_key,
                    lane=lane,
                    tenant_key="__mojing_stable_prompt__",
                    session_key="__shared__",
                    stable_prefix=stable_prefix,
                    tools=tools,
                    prefix_hash=prefix_hash,
                    tool_hash=tool_hash,
                )
            except Exception as exc:
                logger.warning("Volcengine background prefix warmup failed: {}", exc)

        task = asyncio.create_task(_bg())
        if isinstance(self._bg_tasks, set):
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)

    async def aclose(self) -> None:
        pending_tasks: list[asyncio.Task[Any]] = []
        if isinstance(self._bg_tasks, set):
            for t in list(self._bg_tasks):
                if not t.done():
                    t.cancel()
                    pending_tasks.append(t)
            self._bg_tasks.clear()
        if isinstance(self._inflight_prefix_warmups, dict):
            for t in list(self._inflight_prefix_warmups.values()):
                if not t.done():
                    t.cancel()
                    pending_tasks.append(t)
            self._inflight_prefix_warmups.clear()
        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)
        if self._http_client is not None and not getattr(
            self._http_client, "is_closed", False
        ):
            await self._http_client.aclose()

    async def _ensure_prefix_cache(
        self,
        *,
        lane: str,
        tenant_key: str,
        session_key: str,
        stable_prefix: str,
        tools: list[dict[str, Any]] | None,
        force_refresh: bool = False,
    ) -> PrefixCacheEntry | None:
        if not self.config.prefix_cache or not stable_prefix.strip():
            return None

        tool_hash = self._hash_json(tools or [])
        prefix_hash = self._hash(stable_prefix)
        if not force_refresh:
            hit = await self._lookup_prefix_cache(
                lane=lane,
                tenant_key=tenant_key,
                session_key=session_key,
                prefix_hash=prefix_hash,
                tool_hash=tool_hash,
            )
            if hit is not None:
                return hit

            from Mojing.infra.llm_obs import observe_prefix_cache

            observe_prefix_cache(lane, "miss")
        cache_key, _, _ = self._prefix_cache_keys(
            lane=lane,
            tenant_key=tenant_key,
            session_key=session_key,
            prefix_hash=prefix_hash,
            tool_hash=tool_hash,
        )
        return await self._ensure_singleflight_prefix_warmup(
            dedupe_key=cache_key,
            lane=lane,
            tenant_key=tenant_key,
            session_key=session_key,
            stable_prefix=stable_prefix,
            tools=tools,
            prefix_hash=prefix_hash,
            tool_hash=tool_hash,
        )

    async def _prepare_request(
        self,
        messages: Sequence[Message],
        *,
        tools: list[dict[str, Any]] | None,
        stream: bool,
    ) -> dict[str, Any]:
        responses_tools = _convert_openai_tools_to_responses(tools)
        lane, tenant_key, session_key, stable_prefix, tail_messages = (
            self._extract_prompt_parts(messages, self.config.prefix_cache_lane)
        )
        tool_hash = self._hash_json(responses_tools or [])
        prefix_hash = self._hash(stable_prefix) if stable_prefix else ""
        if stable_prefix:
            _, _, prompt_cache_key = self._prefix_cache_keys(
                lane=lane,
                tenant_key=tenant_key,
                session_key=session_key,
                prefix_hash=prefix_hash,
                tool_hash=tool_hash,
            )
        else:
            prompt_cache_key = (
                self.config.prompt_cache_key
                or session_key
                or tenant_key
                or self._affinity
            )

        entry: PrefixCacheEntry | None = None
        if stable_prefix and self.config.prefix_cache:
            try:
                if stream:
                    entry = await self._lookup_prefix_cache(
                        lane=lane,
                        tenant_key=tenant_key,
                        session_key=session_key,
                        prefix_hash=prefix_hash,
                        tool_hash=tool_hash,
                    )
                    if entry is None:
                        from Mojing.infra.llm_obs import observe_prefix_cache

                        observe_prefix_cache(lane, "miss")
                        self._schedule_background_prefix_warmup(
                            lane=lane,
                            stable_prefix=stable_prefix,
                            tools=responses_tools,
                            prefix_hash=prefix_hash,
                            tool_hash=tool_hash,
                        )
                else:
                    entry = await self._ensure_prefix_cache(
                        lane=lane,
                        tenant_key=tenant_key,
                        session_key=session_key,
                        stable_prefix=stable_prefix,
                        tools=responses_tools,
                    )
            except Exception as exc:
                logger.warning("Volcengine prefix cache fallback to cold path: {}", exc)
                entry = None

        if entry is not None:
            kwargs: dict[str, Any] = {
                "model": self.config.model,
                "input": await _refresh_responses_input_images(
                    messages_to_responses_input(tail_messages)
                ),
                "previous_response_id": entry.response_id,
                "max_output_tokens": self.config.max_tokens,
                "temperature": self.config.temperature,
                "stream": stream,
                "extra_body": self._build_extra_body(
                    cache_prefix=False, cache_enabled=True
                ),
                **self._reasoning_kwargs(),
            }
            if self.tool_choice:
                kwargs["tool_choice"] = self.tool_choice
            if prompt_cache_key:
                kwargs["prompt_cache_key"] = prompt_cache_key
            trace_headers = _llm_trace_headers()
            if trace_headers:
                kwargs["extra_headers"] = trace_headers
            return kwargs

        kwargs = {
            "model": self.config.model,
            "input": await _refresh_responses_input_images(
                messages_to_responses_input(messages)
            ),
            "max_output_tokens": self.config.max_tokens,
            "temperature": self.config.temperature,
            "stream": stream,
            "extra_body": self._build_extra_body(
                cache_prefix=False, cache_enabled=False
            ),
            **self._reasoning_kwargs(),
        }
        if responses_tools:
            kwargs["tools"] = responses_tools
        if self.tool_choice:
            kwargs["tool_choice"] = self.tool_choice
        if prompt_cache_key:
            kwargs["prompt_cache_key"] = prompt_cache_key
        trace_headers = _llm_trace_headers()
        if trace_headers:
            kwargs["extra_headers"] = trace_headers
        return kwargs

    async def _stream_once(
        self,
        messages: Sequence[Message],
        tools: list[dict[str, Any]] | None,
    ) -> AsyncIterator[AssistantMessageChunk]:
        self._last_usage = {}
        kwargs = await self._prepare_request(messages, tools=tools, stream=True)
        think_filter = _ThinkTagFilter()
        pending_calls: dict[str, dict[str, Any]] = {}
        out_text_parts: list[str] = []
        out_tool_names: list[str] = []
        t_start = time.monotonic()
        t_start_ns = time.time_ns()
        first_token_at: float | None = None
        first_token_dt: datetime | None = None
        stream = await self._client.responses.create(**kwargs)

        async for event in stream:
            etype = getattr(event, "type", "")
            if etype == "response.output_text.delta":
                clean = think_filter.process(getattr(event, "delta", "") or "")
                if clean:
                    if first_token_at is None:
                        first_token_at = time.monotonic()
                        first_token_dt = datetime.now(UTC)
                    out_text_parts.append(clean)
                    yield AssistantMessageChunk(content=clean)
            elif etype == "response.output_item.added":
                item = getattr(event, "item", None)
                if getattr(item, "type", "") == "function_call":
                    item_id = str(getattr(item, "id", "") or "")
                    pending_calls[item_id] = {
                        "id": str(getattr(item, "call_id", "") or item_id),
                        "name": str(getattr(item, "name", "") or ""),
                        "arguments": str(getattr(item, "arguments", "") or ""),
                    }
            elif etype == "response.function_call_arguments.delta":
                item_id = str(getattr(event, "item_id", "") or "")
                if item_id in pending_calls:
                    pending_calls[item_id]["arguments"] += str(
                        getattr(event, "delta", "") or ""
                    )
            elif etype == "response.output_item.done":
                item = getattr(event, "item", None)
                if getattr(item, "type", "") == "function_call":
                    item_id = str(getattr(item, "id", "") or "")
                    info = pending_calls.pop(item_id, None) or {}
                    call_id = str(
                        getattr(item, "call_id", "") or info.get("id") or item_id
                    )
                    name = str(getattr(item, "name", "") or info.get("name") or "")
                    args = str(
                        getattr(item, "arguments", "") or info.get("arguments") or "{}"
                    )
                    if first_token_at is None:
                        first_token_at = time.monotonic()
                        first_token_dt = datetime.now(UTC)
                    if name:
                        out_tool_names.append(name)
                    yield AssistantMessageChunk(
                        content="",
                        tool_call_chunks=[
                            ToolCallChunk(
                                name=name,
                                args=args,
                                id=call_id,
                                index=0,
                            )
                        ],
                    )
            elif etype == "response.completed":
                resp = getattr(event, "response", None)
                usage = getattr(resp, "usage", None)
                if usage is not None:
                    inp = int(getattr(usage, "input_tokens", 0) or 0)
                    out = int(getattr(usage, "output_tokens", 0) or 0)
                    cached = int(
                        getattr(
                            getattr(usage, "input_tokens_details", None),
                            "cached_tokens",
                            0,
                        )
                        or 0
                    )
                    self._last_usage = {
                        "input_tokens": inp,
                        "output_tokens": out,
                        "total_tokens": inp + out,
                        "cached_tokens": cached,
                    }
                    from Mojing.infra.pii_redactor import redact_for_observability
                    from Mojing.runtime.telemetry import emit_generation_observed

                    end_ns = time.time_ns()
                    full_text = redact_for_observability("".join(out_text_parts).strip())
                    if out_tool_names and full_text:
                        completion_summary: Any = {
                            "text": full_text,
                            "tool_calls": out_tool_names,
                        }
                    elif out_tool_names:
                        completion_summary = {"tool_calls": out_tool_names}
                    else:
                        completion_summary = full_text

                    emit_generation_observed(
                        ttft_seconds=(first_token_at - t_start)
                        if first_token_at is not None
                        else None,
                        input_tokens=inp,
                        output_tokens=out,
                        cached_tokens=cached,
                        model=self.config.model,
                        start_time_ns=t_start_ns,
                        end_time_ns=end_ns,
                        completion_start_time=first_token_dt,
                        duration_ms=round(
                            max(0.0, (end_ns - t_start_ns) / 1_000_000.0), 2
                        ),
                        prompt_summary=_summarize_messages_for_trace(
                            messages, visible_tools=tools
                        ),
                        completion_summary=completion_summary,
                    )

        tail = think_filter.flush()
        if tail:
            yield AssistantMessageChunk(content=tail)

    async def astream(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[Any] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[AssistantMessageChunk]:
        del kwargs
        eff_tools = list(tools) if tools is not None else self.bound_tools
        emitted_any = False
        is_half_open_probe = False
        try:
            is_half_open_probe = await self._circuit_breaker.acquire_slot()
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(max(1, self.config.max_retries + 1)),
                wait=wait_exponential_jitter(
                    multiplier=self.config.retry_base_delay_s,
                    max=self.config.retry_max_delay_s,
                ),
                retry=retry_if_exception_type(_RETRYABLE_ERRORS),
                reraise=True,
            ):
                with attempt:
                    if emitted_any:
                        break
                    async for chunk in self._stream_once(messages, eff_tools):
                        emitted_any = True
                        yield chunk
            await self._circuit_breaker.record_success(is_half_open_probe)
        except CircuitBreakerOpenException as exc:
            if self.fallback_model is not None:
                logger.warning(
                    "VolcengineChatModel circuit OPEN, routing to fallback_model: {}",
                    exc,
                )
                async for chunk in self.fallback_model.astream(
                    messages, tools=eff_tools
                ):
                    yield chunk
                return
            raise
        except Exception as exc:
            await self._circuit_breaker.record_failure(is_half_open_probe)
            if not emitted_any and self.fallback_model is not None:
                logger.warning(
                    "VolcengineChatModel primary failed before first token, falling back: {}",
                    exc,
                )
                async for chunk in self.fallback_model.astream(
                    messages, tools=eff_tools
                ):
                    yield chunk
                return
            raise

    async def ainvoke(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[Any] | None = None,
        **kwargs: Any,
    ) -> AssistantMessage:
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        async for chunk in self.astream(messages, tools=tools, **kwargs):
            if chunk.content:
                text_parts.append(str(chunk.content))
            for tc_chunk in getattr(chunk, "tool_call_chunks", None) or []:
                raw_args = tc_chunk.get("args") or "{}"
                try:
                    parsed = (
                        json.loads(raw_args)
                        if isinstance(raw_args, str)
                        else dict(raw_args)
                    )
                except Exception:
                    parsed = {}
                tool_calls.append(
                    ToolCallDict(
                        name=str(tc_chunk.get("name") or ""),
                        args=parsed,
                        id=str(tc_chunk.get("id") or ""),
                    )
                )
        return AssistantMessage(
            content="".join(text_parts),
            tool_calls=tool_calls,
            usage_metadata=dict(getattr(self, "_last_usage", None) or {}) or None,
        )

    def _generate(
        self,
        messages: list[Message],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        """LangChain BaseChatModel 同步钩子占位: 本适配器为全异步实现，请使用 ainvoke 或 astream。

        入参说明:
            messages: 标准 LangChain 消息列表。
            stop: 可选停止词列表。
            run_manager: 可选 LangChain 回调管理器。

        返回值:
            无返回值，直接抛出 NotImplementedError 防止在事件循环中误用同步阻塞调用。
        """
        del messages, stop, run_manager, kwargs
        raise NotImplementedError(
            "VolcengineChatModel 仅支持异步推理，请调用 ainvoke() 或 astream()。"
        )

    async def _agenerate(
        self,
        messages: list[Message],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        """LangChain BaseChatModel 异步单次补全钩子，桥接至带三层前缀缓存的 ainvoke。

        入参说明:
            messages: 标准 LangChain 消息列表。
            stop: 可选停止词列表。
            run_manager: 可选异步回调管理器。

        返回值:
            封装了完整 AIMessage 的 LangChain ChatResult 对象。
        """
        del stop, run_manager
        msg = await self.ainvoke(messages, **kwargs)
        return ChatResult(generations=[ChatGeneration(message=msg)])

    async def _astream(
        self,
        messages: list[Message],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        """LangChain BaseChatModel 异步流式钩子，桥接至带熔断与禁重放保护的 astream。

        入参说明:
            messages: 标准 LangChain 消息列表。
            stop: 可选停止词列表。
            run_manager: 可选异步回调管理器。

        返回值:
            逐帧产出 LangChain ChatGenerationChunk 的异步生成器。
        """
        del stop
        async for chunk in self.astream(messages, **kwargs):
            gen_chunk = ChatGenerationChunk(message=chunk)
            if run_manager is not None and chunk.content:
                await run_manager.on_llm_new_token(str(chunk.content), chunk=gen_chunk)
            yield gen_chunk
