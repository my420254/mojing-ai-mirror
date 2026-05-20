#!/usr/bin/env python3
"""Probe real /agent/chat ingress serialization through HTTP.

This script sends two overlapping SSE requests to the same session and reports:

1. request start time
2. first visible chunk time
3. done time

The expected first-version behavior is:
  - same session: request 2 should not emit its first chunk before request 1 is done

Usage:
    python script/probe_http_session_ingress.py
    python script/probe_http_session_ingress.py --base-url http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from dataclasses import dataclass, field

import httpx


@dataclass(slots=True)
class HttpProbeResult:
    label: str
    message: str
    started_at: float
    first_chunk_at: float | None = None
    done_at: float | None = None
    error: str | None = None
    chunks: list[str] = field(default_factory=list)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe Mojing /agent/chat ingress serialization.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Server base URL.")
    parser.add_argument("--tenant-key", default="", help="User/tenant id. Defaults to generated probe id.")
    parser.add_argument("--session-id", default="", help="Session id. Defaults to tenant key.")
    parser.add_argument("--message-1", default="你好呀，我想简单聊聊今天的护肤状态。", help="First request message.")
    parser.add_argument("--message-2", default="补充一下，我最近额头有点干。", help="Second request message.")
    parser.add_argument("--stagger-ms", type=int, default=200, help="Delay before firing request 2.")
    parser.add_argument("--timeout", type=float, default=180.0, help="Per-request timeout seconds.")
    return parser.parse_args()


async def _health(base_url: str) -> bool:
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{base_url.rstrip('/')}/health")
            return resp.status_code == 200
    except Exception:
        return False


async def _run_chat(
    *,
    client: httpx.AsyncClient,
    base_url: str,
    tenant_key: str,
    session_id: str,
    label: str,
    message: str,
) -> HttpProbeResult:
    result = HttpProbeResult(
        label=label,
        message=message,
        started_at=time.monotonic(),
    )
    payload = {
        "user_id": tenant_key,
        "session_id": session_id,
        "message": message,
    }

    async with client.stream(
        "POST",
        f"{base_url.rstrip('/')}/agent/chat",
        json=payload,
        headers={"Accept": "text/event-stream"},
    ) as resp:
        resp.raise_for_status()
        buf = ""
        async for raw in resp.aiter_text():
            buf += raw
            while "\n\n" in buf:
                block, buf = buf.split("\n\n", 1)
                for line in block.splitlines():
                    if not line.startswith("data: "):
                        continue
                    try:
                        evt = json.loads(line[6:])
                    except Exception:
                        continue
                    event_type = evt.get("type", "")
                    if event_type == "chunk":
                        text = (evt.get("data") or {}).get("text") or ""
                        if text:
                            result.chunks.append(text)
                            if result.first_chunk_at is None:
                                result.first_chunk_at = time.monotonic()
                    elif event_type == "done":
                        result.done_at = time.monotonic()
                    elif event_type == "error":
                        result.error = (evt.get("data") or {}).get("error") or "unknown"
                        if result.done_at is None:
                            result.done_at = time.monotonic()
    if result.done_at is None:
        result.done_at = time.monotonic()
    return result


def _fmt_offset(ts: float | None, base: float) -> str:
    if ts is None:
        return "-"
    return f"{(ts - base):.3f}s"


def _visible_first_at(result: HttpProbeResult) -> float | None:
    return result.first_chunk_at or result.done_at


async def main() -> int:
    args = _parse_args()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    tenant_key = args.tenant_key.strip() or f"probe_http_ingress_{stamp}"
    session_id = args.session_id.strip() or tenant_key
    base_url = args.base_url.rstrip("/")

    ok = await _health(base_url)
    if not ok:
        print(f"health check failed: {base_url}/health")
        return 1

    async with httpx.AsyncClient(timeout=args.timeout) as client:
        task1 = asyncio.create_task(
            _run_chat(
                client=client,
                base_url=base_url,
                tenant_key=tenant_key,
                session_id=session_id,
                label="req1",
                message=args.message_1,
            )
        )
        await asyncio.sleep(args.stagger_ms / 1000.0)
        task2 = asyncio.create_task(
            _run_chat(
                client=client,
                base_url=base_url,
                tenant_key=tenant_key,
                session_id=session_id,
                label="req2",
                message=args.message_2,
            )
        )
        result1, result2 = await asyncio.gather(task1, task2)

    base = min(result1.started_at, result2.started_at)
    print(f"base_url: {base_url}")
    print(f"tenant_key: {tenant_key}")
    print(f"session_id: {session_id}")
    print(f"stagger: {args.stagger_ms}ms")
    print()
    for result in (result1, result2):
        print(
            f"{result.label}: "
            f"start={_fmt_offset(result.started_at, base)} "
            f"first_chunk={_fmt_offset(result.first_chunk_at, base)} "
            f"done={_fmt_offset(result.done_at, base)} "
            f"chunks={len(result.chunks)} "
            f"error={result.error or '-'}"
        )
        print(f"  message: {result.message}")
        preview = "".join(result.chunks)
        print(f"  reply_preview: {preview[:200] if preview else '-'}")

    req2_visible = _visible_first_at(result2)
    if req2_visible is None or result1.done_at is None:
        print()
        print("verdict: INCONCLUSIVE")
        return 2

    print()
    if req2_visible >= result1.done_at:
        print("verdict: PASS")
        print("reason: req2 first visible output happened after req1 completed")
        return 0

    print("verdict: FAIL")
    print("reason: req2 emitted visible output before req1 completed")
    return 3


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
