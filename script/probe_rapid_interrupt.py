#!/usr/bin/env python3
"""快速打断探针：模拟火山 /v1/chat/completions 连说两句，对照 Agent 日志判断 cancel 时执行到哪一步。

典型用法（先 ./script/start_local_agent.sh）::

    python3 script/probe_rapid_interrupt.py \\
        --base-url http://127.0.0.1:8002 \\
        --interrupt-after-ms 1500 \\
        --follow-up "刚才让你记住的数字是多少？只回答数字。"

验证假设：若在 first_token opener 完成前断开，user 可能尚未进入 loop.messages。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pymysql
from pymysql.cursors import DictCursor

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RUN_DIR = Path(__file__).resolve().parent / "run"

TTFT_MARKERS = (
    ("turn.start", re.compile(r"ttft turn\.start session=(?P<session>\S+) tenant=(?P<tenant>\S+) cold=(?P<cold>\w+) msg_len=(?P<msg_len>\d+)")),
    ("session.ready", re.compile(r"ttft session\.ready \+(?P<ms>\d+)ms history_n=(?P<history_n>\d+)")),
    ("opener.sent", re.compile(r"ttft opener\.sent \+(?P<ms>\d+)ms chars=(?P<chars>\d+)")),
    ("first_token", re.compile(r"ttft first_token \+(?P<ms>\d+)ms")),
    ("stream.done", re.compile(r"ttft stream\.done \+(?P<ms>\d+)ms reply_chars=(?P<reply_chars>\d+)")),
    ("save_turn_fail", re.compile(r"save_turn 失败")),
    ("ingress_cancel_before", re.compile(r"request cancelled before dispatch")),
    ("ingress_cancel_during", re.compile(r"request cancelled during dispatch")),
)


def _load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _required_env() -> dict[str, str]:
    required = ["MYSQL_HOST", "MYSQL_PORT", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DB"]
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        raise RuntimeError(
            "Missing MySQL env: "
            + ", ".join(missing)
            + ". Put them in SimpleClaw/.env or export before running."
        )
    return {key: os.environ[key] for key in required}


def _connect_db():
    env = _required_env()
    return pymysql.connect(
        host=env["MYSQL_HOST"],
        port=int(env["MYSQL_PORT"]),
        user=env["MYSQL_USER"],
        password=env["MYSQL_PASSWORD"],
        database=env["MYSQL_DB"],
        charset="utf8mb4",
        autocommit=True,
        cursorclass=DictCursor,
    )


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


def _max_seq(conn, *, tenant_key: str, session_key: str) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT COALESCE(MAX(seq), 0) AS max_seq
            FROM nb_session_messages
            WHERE tenant_key = %s AND session_key = %s
            """,
            (tenant_key, session_key),
        )
        row = cur.fetchone() or {}
    return int(row.get("max_seq") or 0)


def _new_messages(conn, *, tenant_key: str, session_key: str, after_seq: int) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT seq, role, tool_name, message_json, created_at
            FROM nb_session_messages
            WHERE tenant_key = %s AND session_key = %s AND seq > %s
            ORDER BY seq ASC
            """,
            (tenant_key, session_key, after_seq),
        )
        rows = cur.fetchall() or []
    return [_json_safe(dict(row)) for row in rows]


def _payload(*, tenant_key: str, session_id: str, message: str, model: str) -> dict[str, Any]:
    custom = {
        "user_id": tenant_key,
        "session_id": session_id,
    }
    return {
        "model": model,
        "stream": True,
        "custom": json.dumps(custom, ensure_ascii=False),
        "messages": [{"role": "user", "content": message}],
    }


def _parse_sse_events(buffer: str) -> tuple[list[str], str]:
    events: list[str] = []
    while "\n\n" in buffer:
        block, buffer = buffer.split("\n\n", 1)
        for line in block.splitlines():
            if line.startswith("data:"):
                events.append(line[len("data:"):].strip())
    return events, buffer


def _resolve_log_file(explicit: str) -> Path | None:
    if explicit:
        path = Path(explicit)
        return path if path.exists() else None
    day = time.strftime("%Y-%m-%d")
    candidate = RUN_DIR / "logs" / day / "local-agent.log"
    if candidate.exists():
        return candidate
    # 回退：找最新日志
    log_root = RUN_DIR / "logs"
    if not log_root.exists():
        return None
    files = sorted(log_root.glob("*/*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def _read_log_tail(path: Path, offset: int) -> str:
    with path.open("rb") as fh:
        fh.seek(max(0, offset))
        return fh.read().decode("utf-8", errors="replace")


def _parse_ttft_lines(text: str, *, session_key: str, tenant_key: str) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for line in text.splitlines():
        if session_key not in line and tenant_key not in line and "ttft" not in line and "cancelled" not in line:
            continue
        for name, pattern in TTFT_MARKERS:
            m = pattern.search(line)
            if not m:
                continue
            hits.append({"marker": name, "line": line.strip(), "groups": m.groupdict()})
    return hits


def _visible_chars_from_events(events: list[str]) -> tuple[int, str]:
    parts: list[str] = []
    for data in events:
        if data == "[DONE]":
            continue
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            continue
        for choice in event.get("choices") or []:
            delta = choice.get("delta") or {}
            text = delta.get("content") or ""
            if text:
                parts.append(text)
    preview = "".join(parts)
    return len(preview), preview[:300]


async def _stream_once(
    *,
    base_url: str,
    tenant_key: str,
    session_id: str,
    message: str,
    model: str,
    interrupt_after_ms: float | None,
    interrupt_on_first_event: bool,
    read_until_done: bool,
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
    first_event_at: float | None = None
    events_seen: list[str] = []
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
                    "ok": False,
                    "http_status": resp.status_code,
                    "error_body": body.decode("utf-8", errors="replace")[:2000],
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                    "events_n": 0,
                    "visible_chars": 0,
                    "visible_preview": "",
                    "interrupted": False,
                    "done": False,
                }

            async def _consume() -> None:
                nonlocal buffer, done, interrupted, first_event_at
                async for raw in resp.aiter_text():
                    buffer += raw
                    parsed, buffer = _parse_sse_events(buffer)
                    for data in parsed:
                        if first_event_at is None:
                            first_event_at = time.perf_counter()
                        events_seen.append(data)
                        if data == "[DONE]":
                            done = True
                            return
                        if interrupt_on_first_event and not read_until_done:
                            interrupted = True
                            return

            reader = asyncio.create_task(_consume())
            try:
                if read_until_done:
                    await reader
                elif interrupt_on_first_event:
                    while not reader.done() and not events_seen:
                        await asyncio.sleep(0.01)
                    if events_seen and not done:
                        interrupted = True
                    if not reader.done():
                        reader.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await reader
                else:
                    await asyncio.sleep((interrupt_after_ms or 0) / 1000.0)
                    if not done:
                        interrupted = True
                    if not reader.done():
                        reader.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await reader
            finally:
                if not reader.done():
                    reader.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await reader

    visible_chars, preview = _visible_chars_from_events(events_seen)
    return {
        "ok": True,
        "http_status": 200,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        "first_event_ms": None if first_event_at is None else round((first_event_at - started) * 1000, 1),
        "events_n": len(events_seen),
        "visible_chars": visible_chars,
        "visible_preview": preview,
        "interrupted": interrupted and not done,
        "done": done,
    }


def _infer_stage(markers: list[str]) -> str:
    if "stream.done" in markers:
        return "completed_main_turn"
    if "first_token" in markers or "opener.sent" in markers:
        return "main_loop_started_user_likely_in_memory"
    if "session.ready" in markers:
        return "session_ready_opener_or_loop_pending"
    if "turn.start" in markers:
        return "turn_started_only"
    if "ingress_cancel_before" in markers:
        return "cancelled_before_dispatch"
    if "ingress_cancel_during" in markers:
        return "cancelled_during_dispatch"
    return "no_ttft_markers"


def _verdict(*, stage: str, user_persisted: bool, follow_up_preview: str, secret: str) -> tuple[str, str]:
    if stage in {"cancelled_before_dispatch", "turn_started_only", "session_ready_opener_or_loop_pending"} and not user_persisted:
        note = "快速打断发生在 opener/loop.run 之前，user 未落库。"
        if secret and secret in follow_up_preview:
            note += " 注意：follow-up 仍可能答对（first_token Volc 会话缓存），不能据此否定 loop.messages 丢失。"
            return ("HYPOTHESIS_SUPPORTED", note)
        return ("HYPOTHESIS_SUPPORTED", note + " 上下文可能丢失。")
    if stage == "main_loop_started_user_likely_in_memory" and user_persisted:
        if secret and secret in follow_up_preview:
            return ("HYPOTHESIS_REJECTED", "user 已进内存且落库，follow-up 能答对。")
        return ("INCONCLUSIVE", "user 似乎已进入 loop，但 follow-up 未答对或 LLM 随机。")
    if user_persisted and secret and secret not in follow_up_preview:
        return ("CONTEXT_LOST_IN_MEMORY", "DB 有 user 行但 follow-up 未召回，可能是热会话 cancel 后内存未保留。")
    return ("INCONCLUSIVE", f"stage={stage} user_persisted={user_persisted}")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe rapid interrupt on local /v1/chat/completions.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8002", help="Local agent base URL.")
    parser.add_argument("--log-file", default="", help="Agent log path. Default: script/run/logs/<today>/local-agent.log")
    parser.add_argument("--tenant-key", default="", help="Defaults to generated probe id.")
    parser.add_argument("--session-id", default="", help="Raw session id. Defaults to tenant key.")
    parser.add_argument("--model", default="doubao-seed-2-0-pro-260215")
    parser.add_argument("--message", default="请记住数字 12，后面我会考你。只回复：好的。")
    parser.add_argument("--follow-up", default="刚才让你记住的数字是多少？只回答阿拉伯数字，不要解释。")
    parser.add_argument(
        "--interrupt-after-ms",
        type=float,
        default=1500.0,
        help="Close HTTP stream after this many ms from request start (simulates Broken pipe).",
    )
    parser.add_argument(
        "--interrupt-on-first-event",
        action="store_true",
        help="Close immediately after first SSE event (includes empty role:assistant chunk).",
    )
    parser.add_argument("--skip-follow-up", action="store_true", help="Only run the interrupted first turn.")
    parser.add_argument("--post-wait", type=float, default=2.0, help="Seconds to wait before DB/log read.")
    parser.add_argument("--timeout", type=float, default=120.0)
    return parser.parse_args()


async def main() -> int:
    args = _parse_args()
    _load_env(PROJECT_ROOT / ".env")

    stamp = time.strftime("%Y%m%d_%H%M%S")
    tenant_key = args.tenant_key.strip() or f"probe_rapid_{stamp}"
    raw_session_id = args.session_id.strip() or tenant_key
    session_key = raw_session_id if raw_session_id.startswith("main:") else f"main:{raw_session_id}"
    secret = "12"

    log_path = _resolve_log_file(args.log_file.strip())
    log_offset = log_path.stat().st_size if log_path else 0

    print(f"base_url: {args.base_url.rstrip('/')}")
    print(f"tenant_key: {tenant_key}")
    print(f"session_key: {session_key}")
    print(f"log_file: {log_path or '(none)'} offset={log_offset}")
    print(f"interrupt_after_ms: {args.interrupt_after_ms}")
    print(f"interrupt_on_first_event: {args.interrupt_on_first_event}")
    print()

    conn = _connect_db()
    try:
        before_seq = _max_seq(conn, tenant_key=tenant_key, session_key=session_key)
        print(f"before_max_seq: {before_seq}")
        print(f"message_1: {args.message}")
        print()

        turn1 = await _stream_once(
            base_url=args.base_url,
            tenant_key=tenant_key,
            session_id=raw_session_id,
            message=args.message,
            model=args.model,
            interrupt_after_ms=None if args.interrupt_on_first_event else args.interrupt_after_ms,
            interrupt_on_first_event=args.interrupt_on_first_event,
            read_until_done=False,
            timeout_s=args.timeout,
        )
        print("turn_1_stream:")
        print(json.dumps(turn1, ensure_ascii=False, indent=2))

        await asyncio.sleep(args.post_wait)
        after_turn1_seq = _max_seq(conn, tenant_key=tenant_key, session_key=session_key)
        rows1 = _new_messages(conn, tenant_key=tenant_key, session_key=session_key, after_seq=before_seq)
        log_text = _read_log_tail(log_path, log_offset) if log_path else ""
        markers1 = _parse_ttft_lines(log_text, session_key=session_key, tenant_key=tenant_key)
        marker_names = [m["marker"] for m in markers1]

        print()
        print(f"turn_1_new_history_rows: {len(rows1)} (max_seq {before_seq} -> {after_turn1_seq})")
        for row in rows1:
            print(f"  - seq={row.get('seq')} role={row.get('role')}")
        print()
        print("turn_1_ttft_markers:")
        for hit in markers1:
            print(f"  [{hit['marker']}] {hit['line'][:240]}")

        stage1 = _infer_stage(marker_names)
        user_persisted = any(str(r.get("role")) == "user" for r in rows1)
        print()
        print(f"turn_1_inferred_stage: {stage1}")
        print(f"turn_1_user_persisted: {user_persisted}")

        follow_preview = ""
        if not args.skip_follow_up:
            print()
            print(f"message_2: {args.follow_up}")
            turn2 = await _stream_once(
                base_url=args.base_url,
                tenant_key=tenant_key,
                session_id=raw_session_id,
                message=args.follow_up,
                model=args.model,
                interrupt_after_ms=None,
                interrupt_on_first_event=False,
                read_until_done=True,
                timeout_s=args.timeout,
            )
            print("turn_2_stream:")
            print(json.dumps({k: turn2[k] for k in turn2 if k != "visible_preview"}, ensure_ascii=False, indent=2))
            follow_preview = turn2.get("visible_preview") or ""
            print(f"turn_2_reply_preview: {follow_preview!r}")

        verdict, reason = _verdict(
            stage=stage1,
            user_persisted=user_persisted,
            follow_up_preview=follow_preview,
            secret=secret,
        )
        print()
        print(f"verdict: {verdict}")
        print(f"reason: {reason}")

        if verdict == "HYPOTHESIS_SUPPORTED":
            return 0
        if verdict == "HYPOTHESIS_REJECTED":
            return 1
        return 2
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
