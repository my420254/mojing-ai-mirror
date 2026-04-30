"""Runtime observation helpers."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolCallRecord:
    tool_name: str
    ok: bool
    duration_ms: int
    error: str | None = None


@dataclass
class TurnCapture:
    started_at: float = field(default_factory=time.perf_counter)
    first_token_at: float | None = None
    done_at: float | None = None
    tools: list[ToolCallRecord] = field(default_factory=list)

    def mark_first_token(self) -> None:
        if self.first_token_at is None:
            self.first_token_at = time.perf_counter()

    def mark_done(self) -> None:
        self.done_at = time.perf_counter()

    @property
    def ttft_ms(self) -> int | None:
        if self.first_token_at is None:
            return None
        return int((self.first_token_at - self.started_at) * 1000)

    @property
    def total_ms(self) -> int | None:
        if self.done_at is None:
            return None
        return int((self.done_at - self.started_at) * 1000)

    @property
    def tools_called(self) -> list[str]:
        return [item.tool_name for item in self.tools]


def wrap_tool_registry(registry: Any, capture: TurnCapture):
    """Wrap ToolRegistry.execute for one turn and return a restore callback."""
    original = registry.execute

    async def wrapped(call):
        started = time.perf_counter()
        try:
            result = await original(call)
            capture.tools.append(
                ToolCallRecord(
                    tool_name=call.name,
                    ok=bool(getattr(result, "ok", False)),
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )
            )
            return result
        except Exception as exc:
            capture.tools.append(
                ToolCallRecord(
                    tool_name=call.name,
                    ok=False,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    error=str(exc),
                )
            )
            raise

    registry.execute = wrapped

    def restore() -> None:
        registry.execute = original

    return restore
