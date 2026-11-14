#!/usr/bin/env python3
"""Probe /v1/chat/completions persistence when the client interrupts the stream.

The script:
1. snapshots nb_session_messages for a generated tenant/session,
2. starts a real streaming /v1/chat/completions request,
3. closes the HTTP stream after some visible assistant text,
4. reads the new durable history rows.

This is meant to answer whether an already-dispatched user turn is kept in
agent history when the caller disconnects mid-stream.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from Mojing.config import make_agent_postgres_kwargs
from Mojing.storage.postgres_database import PostgresDatabase


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


async def _connect_db() -> PostgresDatabase:
    db = PostgresDatabase(**make_agent_postgres_kwargs())
    await db.connect()
    return db


def _json_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


async def _max_seq(db: PostgresDatabase, *, session_key: str) -> int:
    row = await db.fetchrow(
        """
        SELECT COALESCE(MAX(seq), -1) AS max_seq
        FROM agent.agent_messages
        WHERE session_id = $1
        """,
        session_key,
    )
    return int((row or {}).get("max_seq", -1))


async def _new_messages(db: PostgresDatabase, *, session_key: str, after_seq: int) -> list[dict[str, Any]]:
    rows = await db.fetch(
        """
        SELECT seq, role, (message_json->>'tool_name') AS tool_name,
               message_json::text AS message_json,
               created_at
        FROM agent.agent_messages
        WHERE session_id = $1 AND seq > $2
        ORDER BY seq ASC
        """,
        session_key,
        after_seq,
    )
    return [_json_safe(dict(r)) for r in rows]
        conn,
        """
        SELECT seq, role, tool_name,
               LEFT(CAST(message_json AS CHAR), 2000) AS message_json,
               created_at
        FROM nb_session_messages
        WHERE tenant_key=%s AND session_key=%s AND seq>%s
        ORDER BY seq ASC
        """,
        (tenant_key, session_key, after_seq),
    )


def _payload(*, tenant_key: str, session_id: str, message: str, model: str) -> dict[str, Any]:
    custom = {
        "user_id": tenant_key,
        "session_id": session_id,
    }
    return {
        "model": model,
        "stream": True,
        "custom": json.dumps(custom, ensure_ascii=False),
        "messages": [
            {"role": "user", "content": message},
        ],
    }


def _parse_sse_events(buffer: str) -> tuple[list[str], str]:
    events: list[str] = []
    while "\n\n" in buffer:
        block, buffer = buffer.split("\n\n", 1)
        for line in block.splitlines():
            if line.startswith("data:"):
                events.append(line[len("data:"):].strip())
    return events, buffer


async def _interrupt_v1_stream(
    *,
    base_url: str,
    tenant_key: str,
    session_id: str,
    message: str,
    model: str,
    interrupt_after_chars: int,
    interrupt_after_seconds: float,
    timeout_s: float,
) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}/v1/chat/completions"
    payload = _payload(
        tenant_key=tenant_key,
        session_id=session_id,
        message=message,
        model=model,
    )
    started = time.perf_counter()
    first_chunk_at: float | None = None
    chunks: list[str] = []
    done = False
    interrupted = False
    buffer = ""

    async with httpx.AsyncClient(timeout=timeout_s) as client:
        async with client.stream(
            "POST",
            url,
            json=payload,
            headers={"Accept": "text/event-stream"},
        ) as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                return {
                    "done": False,
                    "interrupted": False,
                    "http_status": resp.status_code,
                    "error_body": body.decode("utf-8", errors="replace")[:2000],
                    "first_chunk_s": None,
                    "elapsed_s": round(time.perf_counter() - started, 3),
                    "visible_chars": 0,
                    "visible_preview": "",
                }
            async for raw in resp.aiter_text():
                buffer += raw
                events, buffer = _parse_sse_events(buffer)
                for data in events:
                    if data == "[DONE]":
                        done = True
                        break
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    for choice in event.get("choices") or []:
                        delta = choice.get("delta") or {}
                        text = delta.get("content") or ""
                        if not text:
                            continue
                        if first_chunk_at is None:
                            first_chunk_at = time.perf_counter()
                        chunks.append(text)
                elapsed = time.perf_counter() - started
                if done:
                    break
                if sum(len(part) for part in chunks) >= interrupt_after_chars:
                    interrupted = True
                    break
                if elapsed >= interrupt_after_seconds and chunks:
                    interrupted = True
                    break

    return {
        "done": done,
        "interrupted": interrupted and not done,
        "first_chunk_s": None if first_chunk_at is None else round(first_chunk_at - started, 3),
        "elapsed_s": round(time.perf_counter() - started, 3),
        "visible_chars": sum(len(part) for part in chunks),
        "visible_preview": "".join(chunks)[:300],
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe interrupted /v1 stream history persistence.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Server base URL.")
    parser.add_argument("--tenant-key", default="", help="User/tenant id. Defaults to generated probe id.")
    parser.add_argument("--session-id", default="", help="Raw session id. Defaults to tenant key.")
    parser.add_argument("--model", default="mojing-agent", help="Model name to send in request payload.")
    parser.add_argument(
        "--message",
        default=(
            "我想测试一下语音打断。请你用比较长的篇幅，详细讲讲20岁额头长痘、"
            "出油和作息之间可能有什么关系，尽量说得完整一点。"
        ),
        help="User message to send.",
    )
    parser.add_argument("--interrupt-after-chars", type=int, default=80, help="Close stream after this many visible chars.")
    parser.add_argument(
        "--interrupt-after-seconds",
        type=float,
        default=4.0,
        help="Close stream after this many seconds once at least one chunk is visible.",
    )
    parser.add_argument("--post-wait", type=float, default=1.0, help="Seconds to wait before querying DB after disconnect.")
    parser.add_argument("--timeout", type=float, default=120.0, help="HTTP timeout seconds.")
    return parser.parse_args()


async def main() -> int:
    args = _parse_args()
    _load_env(PROJECT_ROOT / ".env")

    stamp = time.strftime("%Y%m%d_%H%M%S")
    tenant_key = args.tenant_key.strip() or f"probe_interrupt_{stamp}"
    raw_session_id = args.session_id.strip() or tenant_key
    session_key = raw_session_id if raw_session_id.startswith("main:") else f"main:{raw_session_id}"

    db = await _connect_db()
    try:
        before_seq = await _max_seq(db, session_key=session_key)
        print(f"base_url: {args.base_url.rstrip('/')}")
        print(f"tenant_key: {tenant_key}")
        print(f"raw_session_id: {raw_session_id}")
        print(f"agent_session_key: {session_key}")
        print(f"before_max_seq: {before_seq}")
        print(f"message: {args.message}")
        print()

        result = await _interrupt_v1_stream(
            base_url=args.base_url,
            tenant_key=tenant_key,
            session_id=raw_session_id,
            message=args.message,
            model=args.model,
            interrupt_after_chars=args.interrupt_after_chars,
            interrupt_after_seconds=args.interrupt_after_seconds,
            timeout_s=args.timeout,
        )
        print("stream_result:")
        print(json.dumps(result, ensure_ascii=False, indent=2))

        await asyncio.sleep(args.post_wait)
        rows = await _new_messages(db, session_key=session_key, after_seq=before_seq)
        print()
        print(f"new_history_rows: {len(rows)}")
        for row in rows:
            print(f"- seq={row.get('seq')} role={row.get('role')} tool={row.get('tool_name') or '-'}")
            print(f"  {row.get('message_json')}")

        roles = [str(row.get("role") or "") for row in rows]
        print()
        if result.get("http_status"):
            print("verdict: REQUEST_FAILED_BEFORE_INTERRUPT")
            return 3
        if "user" in roles:
            print("verdict: USER_TURN_PERSISTED")
            return 0
        print("verdict: USER_TURN_NOT_PERSISTED")
        return 2
    finally:
        await db.disconnect()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
