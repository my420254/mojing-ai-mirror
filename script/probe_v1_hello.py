#!/usr/bin/env python3
"""Minimal probe for POST /v1/chat/completions.

It sends one "你好" user message and prints streamed OpenAI-compatible chunks.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe Mojing /v1/chat/completions with a hello turn.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Server base URL.")
    parser.add_argument("--tenant-key", default="", help="User/tenant id. Defaults to a generated probe id.")
    parser.add_argument("--session-id", default="", help="Session id. Defaults to tenant key.")
    parser.add_argument("--message", default="你好", help="User message to send.")
    parser.add_argument("--model", default="mojing-agent", help="Model name to send in request payload.")
    parser.add_argument("--timeout", type=float, default=120.0, help="HTTP timeout seconds.")
    return parser.parse_args()


def _payload(*, tenant_key: str, session_id: str, message: str, model: str) -> dict:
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


def _iter_sse_lines(resp):
    for raw in resp:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line or not line.startswith("data:"):
            continue
        yield line[len("data:"):].strip()


def main() -> int:
    args = _parse_args()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    tenant_key = args.tenant_key.strip() or f"probe_v1_hello_{stamp}"
    session_id = args.session_id.strip() or tenant_key
    url = f"{args.base_url.rstrip('/')}/v1/chat/completions"
    body = _payload(
        tenant_key=tenant_key,
        session_id=session_id,
        message=args.message,
        model=args.model,
    )

    print(f"url: {url}")
    print(f"tenant_key: {tenant_key}")
    print(f"session_id: {session_id}")
    print(f"message: {args.message}")
    print("assistant: ", end="", flush=True)

    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        method="POST",
    )

    chunks: list[str] = []
    try:
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            for data in _iter_sse_lines(resp):
                if data == "[DONE]":
                    break
                try:
                    event = json.loads(data)
                except json.JSONDecodeError:
                    print(f"\n[non-json event] {data}", file=sys.stderr)
                    continue
                for choice in event.get("choices") or []:
                    delta = choice.get("delta") or {}
                    text = delta.get("content") or ""
                    if text:
                        chunks.append(text)
                        print(text, end="", flush=True)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        print(f"\nHTTP {exc.code}: {detail}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1

    print()
    print(f"reply_chars: {len(''.join(chunks))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
