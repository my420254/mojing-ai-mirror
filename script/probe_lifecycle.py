"""Probe Mojing lifecycle state through HTTP turns plus MySQL snapshots.

This script is intentionally observational: it sends several real /agent/chat
turns, then reads the durable tables so image analysis, profile sync, deep report
generation, dedupe, and message persistence can be inspected together.

Usage:
    python script/probe_lifecycle.py --rounds 2
    python script/probe_lifecycle.py --base-url http://127.0.0.1:8000 --rounds 1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pymysql
from pymysql.cursors import DictCursor


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_IMAGE_URL = "https://mojing-photo-cat.tos-cn-guangzhou.volces.com/test-photos/user290_face_20260406.png"


@dataclass
class TurnResult:
    label: str
    user: str
    reply: str
    ttft_s: float | None
    total_s: float
    done: bool
    error: str | None = None
    chunks: int = 0


@dataclass
class ProbeRound:
    round_no: int
    tenant_key: str
    raw_session_id: str
    session_key: str
    turns: list[dict[str, Any]] = field(default_factory=list)
    snapshots: dict[str, Any] = field(default_factory=dict)
    waits: dict[str, Any] = field(default_factory=dict)


def _load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _json_safe(value: Any) -> Any:
    if isinstance(value, (datetime,)):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


def _short(value: Any, n: int = 500) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= n else text[:n] + "..."


def _required_env() -> dict[str, str]:
    required = ["MYSQL_HOST", "MYSQL_PORT", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DB"]
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        raise RuntimeError(
            "Missing MySQL env: "
            + ", ".join(missing)
            + ". Put them in SimpleClaw/.env or export them before running."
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


def _fetch_all(conn, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    return [_json_safe(dict(row)) for row in rows]


def _fetch_one(conn, sql: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    return _json_safe(dict(row)) if row else None


def snapshot_db(conn, *, tenant_key: str, session_key: str) -> dict[str, Any]:
    """Read the tables that matter for this lifecycle."""
    snapshot: dict[str, Any] = {}
    snapshot["messages_summary"] = _fetch_one(
        conn,
        """
        SELECT COUNT(*) AS count, MAX(seq) AS max_seq, MAX(created_at) AS latest_at
        FROM nb_session_messages
        WHERE tenant_key=%s AND session_key=%s
        """,
        (tenant_key, session_key),
    )
    snapshot["latest_messages"] = _fetch_all(
        conn,
        """
        SELECT seq, role, tool_name,
               LEFT(CAST(message_json AS CHAR), 700) AS message_json,
               created_at
        FROM nb_session_messages
        WHERE tenant_key=%s AND session_key=%s
        ORDER BY seq DESC
        LIMIT 12
        """,
        (tenant_key, session_key),
    )
    snapshot["runtime_tasks"] = _fetch_all(
        conn,
        """
        SELECT task_id, task_type, stream_name, session_key, tool_name,
               status, trace_id, external_job_id,
               business_ref_type, business_ref_id,
               LEFT(summary, 300) AS summary,
               LEFT(last_error, 500) AS last_error,
               created_at, updated_at, completed_at
        FROM nb_runtime_tasks
        WHERE tenant_key=%s
        ORDER BY created_at DESC
        LIMIT 30
        """,
        (tenant_key,),
    )
    snapshot["image_jobs"] = _fetch_all(
        conn,
        """
        SELECT job_id, session_key, image_id, focus, status, external_job_id,
               LEFT(summary_text, 300) AS summary_text,
               LEFT(last_error, 500) AS last_error,
               created_at, updated_at, started_at, completed_at
        FROM nb_image_analysis_jobs
        WHERE tenant_key=%s
        ORDER BY created_at DESC
        LIMIT 10
        """,
        (tenant_key,),
    )
    snapshot["skin_profiles"] = _fetch_all(
        conn,
        """
        SELECT profile_id, session_key, analysis_id, sync_status, sync_reason,
               LEFT(overall_state, 120) AS overall_state,
               synced_to_user_doc_at,
               LEFT(sync_error, 500) AS sync_error,
               created_at, updated_at
        FROM nb_tenant_skin_profiles
        WHERE tenant_key=%s
        ORDER BY created_at DESC
        LIMIT 10
        """,
        (tenant_key,),
    )
    snapshot["user_doc"] = _fetch_one(
        conn,
        """
        SELECT doc_type, doc_name, content_hash, version_no, is_active,
               created_at, updated_at,
               LOCATE('## Learned Skin Profile', content) AS learned_profile_pos,
               LEFT(content, 900) AS content_head
        FROM nb_tenant_documents
        WHERE tenant_key=%s
          AND (doc_name='USER.md' OR doc_type='user' OR doc_type='user_profile')
        ORDER BY updated_at DESC
        LIMIT 1
        """,
        (tenant_key,),
    )
    snapshot["slow_reports"] = _fetch_all(
        conn,
        """
        SELECT report_id, user_id, session_id, status, trace_id,
               model_name, model_version,
               LEFT(summary, 300) AS summary,
               create_time, update_time
        FROM nb_slow_model_reports
        WHERE user_id=%s AND deleted=0
        ORDER BY create_time DESC
        LIMIT 10
        """,
        (tenant_key,),
    )
    snapshot["deep_reports"] = _fetch_all(
        conn,
        """
        SELECT report_id, user_id, session_id, status, trace_id,
               strategy_version, create_time, update_time
        FROM nb_deep_analysis_reports
        WHERE user_id=%s AND deleted=0
        ORDER BY create_time DESC
        LIMIT 10
        """,
        (tenant_key,),
    )
    snapshot["agent_field_reports"] = _fetch_all(
        conn,
        """
        SELECT report_id, user_id, session_id, status, trace_id,
               create_time, update_time
        FROM nb_agent_field_reports
        WHERE user_id=%s AND deleted=0
        ORDER BY create_time DESC
        LIMIT 10
        """,
        (tenant_key,),
    )
    snapshot["skin_diaries"] = _fetch_all(
        conn,
        """
        SELECT id, tenant_key, state, analyzed_at,
               LEFT(summary, 300) AS summary,
               creator, create_time, update_time
        FROM nb_skin_diary_results
        WHERE tenant_key=%s
        ORDER BY analyzed_at DESC
        LIMIT 10
        """,
        (tenant_key,),
    )
    snapshot["tool_invocations"] = _fetch_all(
        conn,
        """
        SELECT invocation_id, session_key, tool_name, tool_category,
               execution_mode, status, runtime_task_id,
               business_ref_type, business_ref_id, trace_id,
               LEFT(output_summary, 300) AS output_summary,
               LEFT(last_error, 500) AS last_error,
               created_at, updated_at, completed_at
        FROM nb_agent_tool_invocations
        WHERE tenant_key=%s
        ORDER BY created_at DESC
        LIMIT 30
        """,
        (tenant_key,),
    )
    return snapshot


def print_snapshot(label: str, snapshot: dict[str, Any]) -> None:
    tasks = snapshot.get("runtime_tasks") or []
    images = snapshot.get("image_jobs") or []
    profiles = snapshot.get("skin_profiles") or []
    slow = snapshot.get("slow_reports") or []
    messages = snapshot.get("messages_summary") or {}

    def compact(rows: list[dict[str, Any]], fields: tuple[str, ...], limit: int = 4) -> list[dict[str, Any]]:
        return [{field: row.get(field) for field in fields} for row in rows[:limit]]

    print(f"\n=== {label} ===")
    print("messages:", messages)
    print("runtime:", compact(tasks, ("task_type", "status", "tool_name", "trace_id", "business_ref_id", "updated_at")))
    print("images:", compact(images, ("status", "external_job_id", "updated_at", "completed_at")))
    print("profiles:", compact(profiles, ("profile_id", "sync_status", "sync_reason", "synced_to_user_doc_at", "updated_at")))
    print("slow_reports:", compact(slow, ("report_id", "status", "trace_id", "session_id", "create_time")))


async def chat_turn(
    *,
    base_url: str,
    tenant_key: str,
    raw_session_id: str,
    message: str,
    media: list[str] | None = None,
    label: str,
    timeout_s: float,
) -> TurnResult:
    payload: dict[str, Any] = {
        "user_id": tenant_key,
        "session_id": raw_session_id,
        "message": message,
    }
    if media:
        payload["media"] = media

    chunks: list[str] = []
    done = False
    error: str | None = None
    ttft_s: float | None = None
    start = time.perf_counter()
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        async with client.stream(
            "POST",
            f"{base_url.rstrip('/')}/agent/chat",
            json=payload,
            headers={"Accept": "text/event-stream"},
        ) as resp:
            resp.raise_for_status()
            buffer = ""
            async for raw in resp.aiter_text():
                buffer += raw
                while "\n\n" in buffer:
                    block, buffer = buffer.split("\n\n", 1)
                    for line in block.splitlines():
                        if not line.startswith("data: "):
                            continue
                        try:
                            evt = json.loads(line[6:])
                        except Exception:
                            continue
                        typ = evt.get("type")
                        if typ == "chunk":
                            text = (evt.get("data") or {}).get("text") or ""
                            if text:
                                if ttft_s is None:
                                    ttft_s = time.perf_counter() - start
                                chunks.append(text)
                        elif typ == "done":
                            done = True
                        elif typ == "error":
                            error = (evt.get("data") or {}).get("error") or "unknown"
    total_s = time.perf_counter() - start
    return TurnResult(
        label=label,
        user=message,
        reply="".join(chunks),
        ttft_s=ttft_s,
        total_s=total_s,
        done=done,
        error=error,
        chunks=len(chunks),
    )


async def wait_until(
    *,
    conn,
    tenant_key: str,
    session_key: str,
    label: str,
    predicate,
    timeout_s: float,
    poll_s: float,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_snapshot: dict[str, Any] = {}
    while True:
        last_snapshot = snapshot_db(conn, tenant_key=tenant_key, session_key=session_key)
        ok, detail = predicate(last_snapshot)
        if ok:
            return {"ok": True, "label": label, "detail": detail, "snapshot": last_snapshot}
        if time.monotonic() >= deadline:
            return {"ok": False, "label": label, "detail": detail, "snapshot": last_snapshot}
        await asyncio.sleep(poll_s)


def image_ready_predicate(snapshot: dict[str, Any]) -> tuple[bool, Any]:
    images = snapshot.get("image_jobs") or []
    latest = images[0] if images else None
    status = str((latest or {}).get("status") or "")
    profiles = snapshot.get("skin_profiles") or []
    latest_profile = profiles[0] if profiles else None
    profile_status = str((latest_profile or {}).get("sync_status") or "")
    if status in {"user_md_synced", "failed"}:
        return True, {"image_status": status, "profile_status": profile_status}
    if profile_status in {"synced", "skipped", "failed"}:
        return True, {"image_status": status, "profile_status": profile_status}
    return False, {"image_status": status, "profile_status": profile_status}


def deep_done_predicate(snapshot: dict[str, Any]) -> tuple[bool, Any]:
    tasks = [row for row in (snapshot.get("runtime_tasks") or []) if row.get("task_type") == "deep_research"]
    latest_task = tasks[0] if tasks else None
    task_status = str((latest_task or {}).get("status") or "")
    slow = snapshot.get("slow_reports") or []
    latest_report = slow[0] if slow else None
    report_status = str((latest_report or {}).get("status") or "")
    if task_status in {"succeeded", "failed"}:
        return True, {"task_status": task_status, "report_status": report_status}
    if report_status in {"done", "error"}:
        return True, {"task_status": task_status, "report_status": report_status}
    return False, {"task_status": task_status, "report_status": report_status}


async def run_one_round(args: argparse.Namespace, round_no: int, conn) -> ProbeRound:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    if args.tenant_key and args.rounds == 1:
        tenant_key = args.tenant_key
    else:
        tenant_key = f"{args.tenant_prefix}_{stamp}_r{round_no:02d}"
    raw_session_id = args.session_id or f"probe_{stamp}_r{round_no:02d}"
    if args.rounds > 1 and args.session_id:
        raw_session_id = f"{raw_session_id}_r{round_no:02d}"
    session_key = f"main:{raw_session_id}"

    result = ProbeRound(
        round_no=round_no,
        tenant_key=tenant_key,
        raw_session_id=raw_session_id,
        session_key=session_key,
    )
    print(f"\n\n######## ROUND {round_no} tenant={tenant_key} session={session_key} ########")

    async def do_turn(label: str, user: str, media: list[str] | None = None) -> None:
        turn = await chat_turn(
            base_url=args.base_url,
            tenant_key=tenant_key,
            raw_session_id=raw_session_id,
            message=user,
            media=media,
            label=label,
            timeout_s=args.http_timeout,
        )
        result.turns.append(_json_safe(turn.__dict__))
        print(f"\n--- {label} ---")
        print(f"user: {user}")
        print(f"ttft={turn.ttft_s:.3f}s total={turn.total_s:.3f}s done={turn.done} error={turn.error}" if turn.ttft_s is not None else f"ttft=None total={turn.total_s:.3f}s done={turn.done} error={turn.error}")
        print("reply:", _short(turn.reply.replace("\n", " | "), 700))
        await asyncio.sleep(args.after_turn_sleep)
        snap = snapshot_db(conn, tenant_key=tenant_key, session_key=session_key)
        result.snapshots[label] = snap
        print_snapshot(label, snap)

    await do_turn("01_normal_chat", "你好呀")
    await do_turn("02_upload_image", "给你一张清晰正脸照，你帮我看看。", media=[args.image_url])
    await do_turn("03_ask_report_too_early", "深度报告好了吗")

    image_wait = await wait_until(
        conn=conn,
        tenant_key=tenant_key,
        session_key=session_key,
        label="wait_image_ready",
        predicate=image_ready_predicate,
        timeout_s=args.image_timeout,
        poll_s=args.poll_interval,
    )
    result.waits["image_ready"] = _json_safe(image_wait)
    print_snapshot("wait_image_ready", image_wait["snapshot"])
    print("wait_image_ready:", image_wait["ok"], image_wait["detail"])

    await do_turn("04_trigger_deep_report", "那你帮我生成一份深度分析报告吧")
    await do_turn("05_duplicate_deep_report", "再帮我生成一遍深度分析报告")

    deep_wait = await wait_until(
        conn=conn,
        tenant_key=tenant_key,
        session_key=session_key,
        label="wait_deep_report_done",
        predicate=deep_done_predicate,
        timeout_s=args.deep_timeout,
        poll_s=args.poll_interval,
    )
    result.waits["deep_report_done"] = _json_safe(deep_wait)
    print_snapshot("wait_deep_report_done", deep_wait["snapshot"])
    print("wait_deep_report_done:", deep_wait["ok"], deep_wait["detail"])

    await do_turn("06_check_report_status", "现在深度报告好了吗")

    final_snapshot = snapshot_db(conn, tenant_key=tenant_key, session_key=session_key)
    result.snapshots["final"] = final_snapshot
    print_snapshot("final", final_snapshot)
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Probe Mojing image/deep-report lifecycle with DB snapshots.")
    parser.add_argument("--base-url", default=os.environ.get("MOJING_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--tenant-prefix", default="probe_lifecycle")
    parser.add_argument("--tenant-key", default="")
    parser.add_argument("--session-id", default="")
    parser.add_argument("--image-url", default=DEFAULT_IMAGE_URL)
    parser.add_argument("--poll-interval", type=float, default=5.0)
    parser.add_argument("--after-turn-sleep", type=float, default=1.5)
    parser.add_argument("--image-timeout", type=float, default=240.0)
    parser.add_argument("--deep-timeout", type=float, default=1800.0)
    parser.add_argument("--http-timeout", type=float, default=120.0)
    parser.add_argument("--env-file", default=str(PROJECT_ROOT / ".env"))
    parser.add_argument("--out", default="")
    return parser.parse_args()


async def main() -> None:
    args = parse_args()
    _load_env(Path(args.env_file))
    conn = _connect_db()
    started_at = datetime.now(timezone.utc)
    report: dict[str, Any] = {
        "started_at": started_at.isoformat(),
        "base_url": args.base_url,
        "rounds": [],
    }
    try:
        for round_no in range(1, max(1, args.rounds) + 1):
            item = await run_one_round(args, round_no, conn)
            report["rounds"].append(_json_safe(item.__dict__))
    finally:
        conn.close()

    out_path = Path(args.out) if args.out else PROJECT_ROOT / "script" / "logs" / f"probe_lifecycle_{started_at.strftime('%Y%m%d_%H%M%S')}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(_json_safe(report), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nProbe report written to: {out_path}")


if __name__ == "__main__":
    asyncio.run(main())
