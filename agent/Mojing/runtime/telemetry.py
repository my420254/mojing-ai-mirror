"""面向运行时层的解耦遥测与链路追踪钩子注册表。

上层应用（如 Mojing）在启动期向此处注册具体的观测回调观察者，从而确保底层
运行时无需反向依赖或导入上层业务模块（遵循依赖倒置原则 DIP）。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_inline_tool_hook: Callable[[str, int], None] | None = None
_durable_tool_hook: Callable[[str, int], None] | None = None
_llm_headers_provider: Callable[[], dict[str, str]] | None = None
_generation_observer: Callable[..., None] | None = None


def register_tool_observers(
    *,
    inline_hook: Callable[[str, int], None] | None = None,
    durable_hook: Callable[[str, int], None] | None = None,
) -> None:
    global _inline_tool_hook, _durable_tool_hook
    if inline_hook is not None:
        _inline_tool_hook = inline_hook
    if durable_hook is not None:
        _durable_tool_hook = durable_hook


def register_llm_observers(
    *,
    headers_provider: Callable[[], dict[str, str]] | None = None,
    generation_observer: Callable[..., None] | None = None,
) -> None:
    global _llm_headers_provider, _generation_observer
    if headers_provider is not None:
        _llm_headers_provider = headers_provider
    if generation_observer is not None:
        _generation_observer = generation_observer


def emit_inline_tool(name: str, elapsed_ms: int) -> None:
    if _inline_tool_hook is not None:
        _inline_tool_hook(name, elapsed_ms)


def emit_durable_tool(name: str, elapsed_ms: int) -> None:
    if _durable_tool_hook is not None:
        _durable_tool_hook(name, elapsed_ms)


def get_llm_call_headers() -> dict[str, str]:
    if _llm_headers_provider is None:
        return {}
    return dict(_llm_headers_provider() or {})


def emit_generation_observed(**kwargs: Any) -> None:
    if _generation_observer is not None:
        _generation_observer(**kwargs)
