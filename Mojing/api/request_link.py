"""Access-log identity for one Agent user turn: TraceId + UserId."""

from __future__ import annotations

import logging
from contextvars import ContextVar, Token
from dataclasses import dataclass, field

from loguru import logger

from simpleclaw.core.timing import elapsed_ms as turn_elapsed_ms

_MISSING = "-"
_DEFAULT_TENANT = "__default__"


@dataclass(slots=True)
class RequestLink:
    trace_id: str = ""
    user_id: str = ""
    ip: str = ""
    method: str = ""
    path: str = ""
    terminal_logged: bool = field(default=False, compare=False)

    def line(self, elapsed_ms: int, message: str) -> str:
        return (
            f"[TraceId:{_dash(self.trace_id)}] [UserId:{_dash(self.user_id)}] "
            f"{_dash(self.ip)} {_dash(self.method)} {_dash(self.path)} "
            f"耗时{max(int(elapsed_ms), 0)}ms - {message}"
        )


_current: ContextVar[RequestLink | None] = ContextVar("mojing_request_link", default=None)


def _dash(value: str | None) -> str:
    text = str(value or "").strip()
    return text if text else _MISSING


def resolve_trace_id(*, header: str | None = None, body: str | None = None) -> str:
    for value in (header, body):
        text = str(value or "").strip()
        if text:
            return text
    return ""


def resolve_user_id(ctx: dict) -> str:
    for key in ("owner_user_id", "external_user_id", "tenant_key"):
        text = str(ctx.get(key) or "").strip()
        if text and text != _DEFAULT_TENANT:
            return text
    return ""


def attach_http_request_link(ctx: dict, request) -> None:
    ctx["request_trace_id"] = resolve_trace_id(
        header=_header(request, "X-Trace-Id"),
        body=ctx.get("upstream_trace_id"),
    )
    ctx["request_user_id"] = resolve_user_id(ctx)
    ctx["request_method"] = str(getattr(request, "method", "") or "").strip()
    url = getattr(request, "url", None)
    ctx["request_path"] = str(getattr(url, "path", "") or "").strip() if url is not None else ""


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
        if ms < 0:
            ms = 0
    else:
        ms = max(int(elapsed_ms), 0)
    logger.info(link.line(ms, message))


def log_started() -> None:
    log("Agent开始处理", elapsed_ms=0)


def log_opener_first_token() -> None:
    log("Agent小模型打出第一个字")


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


def log_turn_done() -> None:
    _log_terminal("Agent本轮结束")


def log_turn_interrupted() -> None:
    _log_terminal("Agent本轮被打断")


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
