"""Probe SessionIngressQueue / SessionTurnScheduler behavior with a fake turn runner.

This script is intentionally narrow. It does not call the real HTTP API or LLM.
It validates the ingress admission semantics we just added:

1. same session -> serial execution
2. different sessions -> can run concurrently
3. ingress status progresses to delivered

Usage:
    python script/probe_session_ingress.py
"""

from __future__ import annotations

import asyncio
import sys
import time
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from Mojing.api.session_ingress import MainSessionIngressCoordinator, UserTurnExecutionContext


@dataclass(slots=True)
class TurnSpan:
    ingress_id: str
    session_key: str
    message: str
    started_at: float
    finished_at: float


class FakeTurnRunner:
    def __init__(self, sleep_s: float = 0.8) -> None:
        self.sleep_s = sleep_s
        self._spans: list[TurnSpan] = []
        self._lock = asyncio.Lock()

    @property
    def spans(self) -> list[TurnSpan]:
        return list(self._spans)

    async def __call__(self, ctx: UserTurnExecutionContext) -> None:
        started_at = time.monotonic()
        await ctx.queue.put(ctx.on_text(f"[start]{ctx.message}"))
        await asyncio.sleep(self.sleep_s)
        await ctx.queue.put(ctx.on_text(f"[done]{ctx.message}"))
        await ctx.queue.put(ctx.on_done())
        await ctx.queue.put(None)
        finished_at = time.monotonic()
        async with self._lock:
            self._spans.append(
                TurnSpan(
                    ingress_id=ctx.ingress_id,
                    session_key=ctx.session_key,
                    message=ctx.message,
                    started_at=started_at,
                    finished_at=finished_at,
                )
            )


async def _read_stream(queue: asyncio.Queue[str | None]) -> list[str]:
    chunks: list[str] = []
    while True:
        item = await queue.get()
        if item is None:
            return chunks
        chunks.append(item)


async def _wait_terminal(coordinator: MainSessionIngressCoordinator, ingress_id: str, timeout_s: float = 10.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        item = await coordinator.store.get(ingress_id)
        if item is not None and item.is_terminal():
            return item
        await asyncio.sleep(0.05)
    raise TimeoutError(f"ingress did not reach terminal status in {timeout_s}s: {ingress_id}")


def _fmt_text(token: str) -> str:
    return token


def _fmt_done() -> str:
    return "[done-event]"


def _fmt_error(message: str) -> str:
    return f"[error]{message}"


async def _submit(
    coordinator: MainSessionIngressCoordinator,
    *,
    tenant_key: str,
    session_key: str,
    message: str,
) -> tuple[str, asyncio.Queue[str | None], asyncio.Task[list[str]]]:
    queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=64)
    ingress_id = await coordinator.submit_user_message(
        session_key=session_key,
        tenant_key=tenant_key,
        message=message,
        queue=queue,
        on_text=_fmt_text,
        on_done=_fmt_done,
        on_error=_fmt_error,
    )
    read_task = asyncio.create_task(_read_stream(queue))
    return ingress_id, queue, read_task


def _print_header(title: str) -> None:
    print()
    print("=" * 80)
    print(title)
    print("=" * 80)


async def probe_same_session() -> None:
    _print_header("Probe 1: same session should stay serial")
    runner = FakeTurnRunner(sleep_s=0.8)
    coordinator = MainSessionIngressCoordinator(runner)

    tenant_key = "probe_ingress_same_session"
    session_key = "main:probe-ingress-serial"

    ingress1, _, read1 = await _submit(
        coordinator,
        tenant_key=tenant_key,
        session_key=session_key,
        message="first message",
    )
    await asyncio.sleep(0.1)
    ingress2, _, read2 = await _submit(
        coordinator,
        tenant_key=tenant_key,
        session_key=session_key,
        message="second message",
    )

    item1, item2 = await asyncio.gather(
        _wait_terminal(coordinator, ingress1),
        _wait_terminal(coordinator, ingress2),
    )
    chunks1, chunks2 = await asyncio.gather(read1, read2)

    spans = sorted(runner.spans, key=lambda span: span.started_at)
    for span in spans:
        print(
            f"turn session={span.session_key} message={span.message!r} "
            f"start={span.started_at:.3f} end={span.finished_at:.3f}"
        )

    if len(spans) != 2:
        raise AssertionError(f"expected 2 spans, got {len(spans)}")
    if spans[1].started_at < spans[0].finished_at:
        raise AssertionError("same-session turns overlapped; expected strict serialization")
    if item1.status != "delivered" or item2.status != "delivered":
        raise AssertionError(f"unexpected terminal status: {item1.status=}, {item2.status=}")

    print(f"ingress1={ingress1} status={item1.status} stream={chunks1}")
    print(f"ingress2={ingress2} status={item2.status} stream={chunks2}")
    print("result: PASS")


async def probe_cross_session() -> None:
    _print_header("Probe 2: different sessions can overlap")
    runner = FakeTurnRunner(sleep_s=0.8)
    coordinator = MainSessionIngressCoordinator(runner)

    tenant_key = "probe_ingress_cross_session"

    ingress1, _, read1 = await _submit(
        coordinator,
        tenant_key=tenant_key,
        session_key="main:probe-cross-a",
        message="session a",
    )
    ingress2, _, read2 = await _submit(
        coordinator,
        tenant_key=tenant_key,
        session_key="main:probe-cross-b",
        message="session b",
    )

    item1, item2 = await asyncio.gather(
        _wait_terminal(coordinator, ingress1),
        _wait_terminal(coordinator, ingress2),
    )
    chunks1, chunks2 = await asyncio.gather(read1, read2)

    spans = sorted(runner.spans, key=lambda span: span.started_at)
    for span in spans:
        print(
            f"turn session={span.session_key} message={span.message!r} "
            f"start={span.started_at:.3f} end={span.finished_at:.3f}"
        )

    if len(spans) != 2:
        raise AssertionError(f"expected 2 spans, got {len(spans)}")
    if spans[1].started_at >= spans[0].finished_at:
        raise AssertionError("different-session turns did not overlap; expected parallel dispatch")
    if item1.status != "delivered" or item2.status != "delivered":
        raise AssertionError(f"unexpected terminal status: {item1.status=}, {item2.status=}")

    print(f"ingress1={ingress1} status={item1.status} stream={chunks1}")
    print(f"ingress2={ingress2} status={item2.status} stream={chunks2}")
    print("result: PASS")


async def main() -> None:
    print(f"project_root={PROJECT_ROOT}")
    await probe_same_session()
    await probe_cross_session()


if __name__ == "__main__":
    asyncio.run(main())
