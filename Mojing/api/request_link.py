"""单次 Agent 用户回合的访问日志链路标识：TraceId + UserId。"""

from __future__ import annotations

import hashlib
import logging
import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass, field

from loguru import logger

from Mojing.runtime.timing import elapsed_ms as turn_elapsed_ms

_MISSING = "-"
_DEFAULT_TENANT = "__default__"
_CLIP_CHARS = 80
_BUTTON_PHOTO_MESSAGE = "用户按了拍照键，照片已拍好，请基于这张图分析。"


@dataclass(slots=True)
class RequestLink:
    trace_id: str = ""
    user_id: str = ""
    ip: str = ""
    method: str = ""
    path: str = ""
    started_note: str = ""
    terminal_logged: bool = field(default=False, compare=False)

    def line(self, elapsed_ms: int, message: str) -> str:
        return (
            f"[TraceId:{_dash(self.trace_id)}] [UserId:{_dash(self.user_id)}] "
            f"{_dash(self.ip)} {_dash(self.method)} {_dash(self.path)} "
            f"耗时{max(int(elapsed_ms), 0)}ms - {message}"
        )


_current: ContextVar[RequestLink | None] = ContextVar(
    "mojing_request_link", default=None
)


def _dash(value: str | None) -> str:
    text = str(value or "").strip()
    return text if text else _MISSING


def fold_text(value: str | None) -> str:
    return " ".join(str(value or "").split())


def clip_text(value: str | None, *, limit: int = _CLIP_CHARS) -> str:
    text = fold_text(value)
    if len(text) <= limit:
        return text
    return f"{text[:limit]}…"


def quoted_preview(value: str | None) -> str:
    text = clip_text(value)
    return f"「{text}」" if text else ""


def resolve_started_channel(ctx: dict) -> str:
    meta = ctx.get("metadata") if isinstance(ctx.get("metadata"), dict) else {}
    trigger = str(meta.get("trigger") or "").strip()
    meta_source = str(meta.get("source") or "").strip()
    delivery = str(ctx.get("delivery_format") or "").strip()
    surface = str(ctx.get("prompt_surface") or "").strip()
    source = str(ctx.get("source") or "").strip()
    if trigger == "hardware_button_photo":
        return "按键拍照"
    if delivery == "openai_compatible" or meta_source == "volc_rtc_agent_forward":
        return "RTC"
    if surface == "device" or source == "device":
        return "硬件"
    return "小程序"


def format_started_note(ctx: dict) -> str:
    channel = resolve_started_channel(ctx)
    media = ctx.get("media") if isinstance(ctx.get("media"), list) else []
    has_media = any(str(item or "").strip() for item in media)
    note = channel + ("带图" if has_media else "")
    if channel != "按键拍照":
        from Mojing.infra.pii_redactor import redact_pii

        message = fold_text(redact_pii(ctx.get("message")))
        if message != _BUTTON_PHOTO_MESSAGE:
            note += quoted_preview(message)
    return note


def format_started_message(note: str | None = None) -> str:
    text = str(note or "").strip()
    return f"Agent开始处理 {text}" if text else "Agent开始处理"


def format_turn_done_message(reply: str | None = None) -> str:
    from Mojing.infra.pii_redactor import redact_pii

    folded = fold_text(redact_pii(reply))
    preview = quoted_preview(folded)
    if preview:
        return f"Agent本轮结束{preview}共{len(folded)}字"
    return f"Agent本轮结束 共{len(folded)}字"


def format_turn_interrupted_message(reply: str | None = None) -> str:
    from Mojing.infra.pii_redactor import redact_pii

    preview = quoted_preview(redact_pii(reply))
    return f"Agent本轮被打断{preview}" if preview else "Agent本轮被打断"


def normalize_trace_id(trace_id: str | None) -> str:
    """返回规范化的 32 位十六进制 W3C trace-id；若输入均无效则返回空字符串。"""
    text = str(trace_id or "").strip().lower().replace("-", "")
    if len(text) == 32 and all(c in "0123456789abcdef" for c in text):
        return text
    if text:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]
    return ""


def format_traceparent(trace_id: str | None, *, span_id: str | None = None) -> str:
    """为发往大模型的出站 HTTP 请求构造 W3C ''00-{trace-id}-{span-id}-01'' 格式的 traceparent 值。"""
    tid = normalize_trace_id(trace_id)
    if not tid:
        return ""
    sid = str(span_id or "").strip().lower()
    if len(sid) != 16 or any(c not in "0123456789abcdef" for c in sid):
        sid = uuid.uuid4().hex[:16]
    return f"00-{tid}-{sid}-01"


def llm_call_headers() -> dict[str, str]:
    """构造需附加到本回合大模型出站 HTTP 请求的追踪头；若存在有效 OTel Span 则优先复用之。"""
    link = current()
    trace_id = str(link.trace_id or "").strip() if link is not None else ""
    if not trace_id:
        return {}
    headers = {
        "X-Trace-Id": trace_id,
        "X-Client-Request-Id": trace_id,
    }
    span_id: str | None = None
    try:
        from opentelemetry import trace as otel_trace

        span_ctx = otel_trace.get_current_span().get_span_context()
        if span_ctx.is_valid:
            span_id = format(span_ctx.span_id, "016x")
    except Exception:
        span_id = None
    traceparent = format_traceparent(trace_id, span_id=span_id)
    if traceparent:
        headers["traceparent"] = traceparent
    return headers


def parse_w3c_traceparent(val: str | None) -> str:
    """从标准 W3C traceparent 请求头(00-{trace_id}-{span_id}-{flags})中提取 32 位 trace_id。"""
    if not val:
        return ""
    parts = str(val).strip().split("-")
    if len(parts) >= 4 and len(parts[1]) == 32 and parts[1] != "0" * 32:
        return parts[1]
    return ""


def resolve_trace_id(*, header: str | None = None, body: str | None = None) -> str:
    for value in (header, body):
        text = str(value or "").strip()
        if text:
            return text
    return ""


def resolve_active_trace_id(explicit: str | None = None) -> str:
    """优先保留显式 trace_id 或当前请求链路的 X-Trace-Id，缺失时才兜底生成新 ID。"""
    clean = str(explicit or "").strip()
    if clean:
        return clean
    link = current()
    if link is not None:
        link_tid = str(link.trace_id or "").strip()
        if link_tid:
            return link_tid
    return uuid.uuid4().hex


def mask_identifier(value: str | None) -> str:
    """对租户/用户/设备 UUID 等敏感标识做短掩码，严禁在日志中输出完整明文 UUID。"""
    text = str(value or "").strip()
    if not text:
        return "-"
    if len(text) <= 8:
        return f"***{text[-2:]}" if len(text) > 2 else "***"
    return f"{text[:4]}...{text[-4:]}"


def has_valid_internal_gateway_auth(request) -> bool:
    """校验网关/业务总管内部共享密钥（constant-time comparison）。"""
    import hmac

    from Mojing.config import make_backend_agent_projection_token

    expected = make_backend_agent_projection_token()
    if not expected:
        return False
    internal_hdr = str(request.headers.get("X-Mojing-Internal-Token") or "").strip()
    if internal_hdr and hmac.compare_digest(internal_hdr, expected):
        return True
    auth_hdr = str(request.headers.get("Authorization") or "").strip()
    if auth_hdr and hmac.compare_digest(auth_hdr, f"Bearer {expected}"):
        return True
    return False


def resolve_user_id(ctx: dict) -> str:
    for key in ("owner_user_id", "external_user_id", "tenant_key"):
        text = str(ctx.get(key) or "").strip()
        if text and text != _DEFAULT_TENANT:
            return text
    return ""


def attach_http_request_link(ctx: dict, request) -> None:
    """从当前 HTTP 请求提取 TraceId、UserId、请求方法与路径，用于全链路访问日志关联。

    method 与 path 严格保留 ''request'' 上的原始到达值，绝不伪造回填为
    POST /agent/ingress；缺失值渲染为 ''-''。由于 Agent 侧不直接持有客户端真实 IP，
    IP 字段保持为空并同样渲染为 ''-''。同时兼容 X-Trace-Id 与标准 W3C traceparent 请求头。
    """
    raw_header = _header(request, "X-Trace-Id")
    if not raw_header:
        raw_header = parse_w3c_traceparent(_header(request, "traceparent"))
    ctx["request_trace_id"] = resolve_trace_id(
        header=raw_header,
        body=ctx.get("upstream_trace_id"),
    )
    ctx["request_user_id"] = resolve_user_id(ctx)
    ctx["request_method"] = str(getattr(request, "method", "") or "").strip()
    url = getattr(request, "url", None)
    ctx["request_path"] = (
        str(getattr(url, "path", "") or "").strip() if url is not None else ""
    )
    state = getattr(request, "state", None)
    if state is not None and ctx.get("request_trace_id"):
        state.trace_id = ctx["request_trace_id"]


def link_from_ctx(ctx: dict) -> RequestLink | None:
    trace_id = str(ctx.get("request_trace_id") or "").strip()
    user_id = str(ctx.get("request_user_id") or "").strip()
    if not trace_id and not user_id:
        return None
    return RequestLink(
        trace_id=trace_id,
        user_id=user_id,
        method=str(ctx.get("request_method") or "").strip(),
        path=str(ctx.get("request_path") or "").strip(),
        started_note=format_started_note(ctx),
    )


def _header(request, name: str) -> str:
    headers = getattr(request, "headers", None)
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return ""
    for key in (name, name.lower(), name.upper()):
        value = getter(key)
        if value:
            return str(value).strip()
    return ""


def bind(link: RequestLink) -> Token[RequestLink | None]:
    link.terminal_logged = False
    return _current.set(link)


def reset(token: Token[RequestLink | None]) -> None:
    _current.reset(token)


def current() -> RequestLink | None:
    return _current.get()


def log(message: str, *, elapsed_ms: int | None = None) -> None:
    link = _current.get()
    if link is None:
        return
    if elapsed_ms is None:
        ms = turn_elapsed_ms()
        ms = max(ms, 0)
    else:
        ms = max(int(elapsed_ms), 0)
    logger.info(link.line(ms, message))


def log_started() -> None:
    link = _current.get()
    note = link.started_note if link is not None else ""
    log(format_started_message(note), elapsed_ms=0)


def log_main_first_token() -> None:
    log("Agent主模型打出第一个字")


def log_inline_tool(name: str, elapsed_ms: int) -> None:
    text = str(name or "").strip() or "unknown"
    log(f"Agent同步调用工具{text}完成", elapsed_ms=elapsed_ms)


def log_durable_tool(name: str, elapsed_ms: int) -> None:
    text = str(name or "").strip() or "unknown"
    log(f"Agent调用工具{text}已提交异步任务", elapsed_ms=elapsed_ms)


def _log_terminal(message: str) -> None:
    link = _current.get()
    if link is None or link.terminal_logged:
        return
    link.terminal_logged = True
    log(message)


def log_turn_done(reply: str | None = None) -> None:
    _log_terminal(format_turn_done_message(reply))


def log_turn_interrupted(reply: str | None = None) -> None:
    _log_terminal(format_turn_interrupted_message(reply))


def log_turn_failed(code: str = "TURN_ERROR") -> None:
    text = str(code or "").strip() or "TURN_ERROR"
    _log_terminal(f"Agent本轮失败({text})")


class SkipHealthAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            message = str(getattr(record, "msg", "") or "")
        return "/health" not in message


def install_health_access_filter() -> None:
    access = logging.getLogger("uvicorn.access")
    if any(isinstance(item, SkipHealthAccessFilter) for item in access.filters):
        return
    access.addFilter(SkipHealthAccessFilter())


def _register_runtime_telemetry() -> None:
    from Mojing.runtime.telemetry import register_llm_observers, register_tool_observers

    register_tool_observers(inline_hook=log_inline_tool, durable_hook=log_durable_tool)
    register_llm_observers(headers_provider=llm_call_headers)


_register_runtime_telemetry()
