"""Scenario runner entrypoint."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from simpleclaw.core.events import DoneEvent, ErrorEvent, TextEvent

from Mojing.api.container import build_container
from Mojing.api.routes.chat import _enqueue_post_turn_tasks, _ingest_uploaded_images
from Mojing.tools.recall_memory import needs_memory_recall

from script.runner.assertions import evaluate_checks
from script.runner.capture import TurnCapture, wrap_tool_registry
from script.runner.logger import RunLogger
from script.runner.reporter import write_report


async def run_scenario(path: Path, *, run_dir: Path | None = None) -> dict[str, Any]:
    scenario = yaml.safe_load(path.read_text(encoding="utf-8"))
    if scenario.get("agent") != "main":
        raise NotImplementedError("MVP runner currently supports agent: main only")

    run_dir = run_dir or _default_run_dir()
    log = RunLogger(run_dir / f"{scenario['id']}.log")
    log.write(f"SCENARIO START {scenario['id']} file={path}")

    _isolate_task_queue_for_runner()
    container = await build_container()
    tenant_key = scenario.get("tenant_key") or f"test_{scenario['id']}_{datetime.now().strftime('%Y%m%d%H%M%S')}"
    session_key = scenario.get("session_key") or f"main:{tenant_key}"
    stage = scenario.get("initial_stage") or "novice"

    try:
        await container.tenant_state_repo.save_journey(
            tenant_key,
            {"stage": stage, "milestones": {}},
        )

        turns: list[dict[str, Any]] = []
        for index, turn in enumerate(scenario.get("turns") or [], start=1):
            result = await _run_main_turn(
                container,
                tenant_key=tenant_key,
                session_key=session_key,
                turn=turn,
                index=index,
                default_wait_s=float(scenario.get("wait_side_effects_s") or 0),
            )
            hard = evaluate_checks(turn.get("hard_assertions"), result)
            soft = evaluate_checks(turn.get("soft_checks"), result)
            result["hard_assertions"] = [r.__dict__ for r in hard]
            result["soft_checks"] = [r.__dict__ for r in soft]
            result["verdict"] = "PASS" if all(r.passed for r in hard) else "FAIL"
            turns.append(result)

            log.write(
                "TURN {idx} phase={phase} measure={measure} verdict={verdict} "
                "ttft={ttft}ms total={total}ms tools={tools}".format(
                    idx=index,
                    phase=result.get("phase"),
                    measure=result.get("measure"),
                    verdict=result["verdict"],
                    ttft=result.get("ttft_ms"),
                    total=result.get("total_ms"),
                    tools=result.get("tools_called"),
                )
            )
            if result["verdict"] == "FAIL":
                for item in result["hard_assertions"]:
                    if not item["passed"]:
                        log.write(f"  FAIL {item['name']} {item['detail']}")

        verdict = "PASS" if all(t["verdict"] == "PASS" for t in turns) else "FAIL"
        output = {
            "scenario": scenario["id"],
            "tenant_key": tenant_key,
            "session_key": session_key,
            "verdict": verdict,
            "turns": turns,
        }
        report_path = write_report(run_dir, output)
        log.write(f"SCENARIO END {scenario['id']} verdict={verdict} report={report_path}")
        return output
    finally:
        await _shutdown_container(container)


def _isolate_task_queue_for_runner() -> None:
    """Use an in-process task queue by default so scenario runs are deterministic."""
    use_redis = os.getenv("SCENARIO_RUNNER_USE_REDIS", "").strip().lower()
    if use_redis in {"1", "true", "yes", "on"}:
        return
    os.environ["REDIS_URL"] = ""


async def _run_main_turn(
    container,
    *,
    tenant_key: str,
    session_key: str,
    turn: dict[str, Any],
    index: int,
    default_wait_s: float,
) -> dict[str, Any]:
    message = str(turn.get("user") or "")
    media = list(turn.get("media") or [])
    phase = turn.get("phase") or "measured"
    measure = bool(turn.get("measure", phase == "measured"))
    before = await _snapshot(container, tenant_key, session_key)

    if media:
        await _ingest_uploaded_images(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            media=media,
            message_id=None,
            query=message,
        )

    loop = await container.sessions.get_or_create(session_key, tenant_key)
    await container.sessions.maybe_compress(session_key, tenant_key)
    messages_before = len(loop.messages)

    dynamic_sections = await container.main_agent.fetch_dynamic_sections(
        tenant_key,
        image_just_uploaded=bool(media),
    )
    reminder = await container.main_agent.fetch_reminder(tenant_key)
    if needs_memory_recall(message):
        recall_hint = (
            "【需要回忆历史】用户在询问过去发生的事。"
            "请先用一句温暖简短的话告知用户稍等，再调用 recall_memory 工具。"
        )
        reminder = f"{reminder}\n\n{recall_hint}" if reminder else recall_hint

    container.sessions.set_turn_context(
        session_key,
        tenant_key=tenant_key,
        query=message,
        media=media,
    )

    capture = TurnCapture()
    restore = wrap_tool_registry(loop.tool_registry, capture)
    reply_parts: list[str] = []
    error: str | None = None

    try:
        async for event in loop.run(
            message,
            dynamic_sections=dynamic_sections,
            reminder=reminder,
            media=media,
        ):
            if isinstance(event, TextEvent):
                capture.mark_first_token()
                reply_parts.append(event.token)
            elif isinstance(event, DoneEvent):
                capture.mark_done()
            elif isinstance(event, ErrorEvent):
                error = event.message
                capture.mark_done()
    finally:
        restore()

    reply = "".join(reply_parts)
    await container.sessions.save_turn(session_key, tenant_key, messages_before)
    if reply and container.runtime is not None:
        await _enqueue_post_turn_tasks(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            user_message=message,
            assistant_reply=reply,
            media=media,
        )
    wait_s = float(turn.get("wait_side_effects_s", default_wait_s) or 0)
    if wait_s > 0:
        await asyncio.sleep(wait_s)
    after = await _snapshot(container, tenant_key, session_key)
    after = await _wait_until_checks(
        container,
        tenant_key=tenant_key,
        session_key=session_key,
        before=before,
        after=after,
        turn=turn,
        reply=reply,
        error=error,
        capture=capture,
    )
    doc_delta = _doc_delta(before, after)
    runtime_tasks_created = _runtime_tasks_created(before, after)
    image_jobs_created = _image_jobs_created(before, after)
    cron_jobs_created = _cron_jobs_created(before, after)
    session_delta = _session_delta(before, after)
    subagent_session_delta = _subagent_session_delta(before, after)

    return {
        "turn": index,
        "user": message,
        "phase": phase,
        "measure": measure,
        "reply": reply,
        "error": error,
        "ttft_ms": capture.ttft_ms,
        "total_ms": capture.total_ms,
        "tools_called": capture.tools_called,
        "tools": [item.__dict__ for item in capture.tools],
        "runtime_tasks_created": runtime_tasks_created,
        "image_jobs_created": image_jobs_created,
        "cron_jobs_created": cron_jobs_created,
        "docs_before": before["docs"],
        "docs_after": after["docs"],
        "doc_delta": doc_delta,
        "runtime_tasks_after": after["runtime_tasks"],
        "image_jobs_before": before["image_jobs"],
        "image_jobs_after": after["image_jobs"],
        "cron_jobs_before": before["cron_jobs"],
        "cron_jobs_after": after["cron_jobs"],
        "session_before": before["session"],
        "session_after": after["session"],
        "session_delta": session_delta,
        "subagent_sessions_before": before["subagent_sessions"],
        "subagent_sessions_after": after["subagent_sessions"],
        "subagent_session_delta": subagent_session_delta,
    }


async def _wait_until_checks(
    container,
    *,
    tenant_key: str,
    session_key: str,
    before: dict[str, Any],
    after: dict[str, Any],
    turn: dict[str, Any],
    reply: str,
    error: str | None,
    capture: TurnCapture,
) -> dict[str, Any]:
    wait_until = turn.get("wait_until") or []
    if not wait_until:
        return after

    timeout_s = float(turn.get("wait_until_timeout_s") or 60)
    interval_s = float(turn.get("wait_until_interval_s") or 2)
    deadline = time.monotonic() + max(0, timeout_s)

    while True:
        probe = _probe_turn_result(
            before=before,
            after=after,
            reply=reply,
            error=error,
            capture=capture,
        )
        checks = evaluate_checks(wait_until, probe)
        if checks and all(item.passed for item in checks):
            return after
        if time.monotonic() >= deadline:
            return after
        await asyncio.sleep(max(0.1, interval_s))
        after = await _snapshot(container, tenant_key, session_key)


def _probe_turn_result(
    *,
    before: dict[str, Any],
    after: dict[str, Any],
    reply: str,
    error: str | None,
    capture: TurnCapture,
) -> dict[str, Any]:
    return {
        "reply": reply,
        "error": error,
        "ttft_ms": capture.ttft_ms,
        "total_ms": capture.total_ms,
        "tools_called": capture.tools_called,
        "tools": [item.__dict__ for item in capture.tools],
        "runtime_tasks_created": _runtime_tasks_created(before, after),
        "image_jobs_created": _image_jobs_created(before, after),
        "cron_jobs_created": _cron_jobs_created(before, after),
        "docs_before": before["docs"],
        "docs_after": after["docs"],
        "doc_delta": _doc_delta(before, after),
        "runtime_tasks_after": after["runtime_tasks"],
        "image_jobs_before": before["image_jobs"],
        "image_jobs_after": after["image_jobs"],
        "cron_jobs_before": before["cron_jobs"],
        "cron_jobs_after": after["cron_jobs"],
        "session_before": before["session"],
        "session_after": after["session"],
        "session_delta": _session_delta(before, after),
        "subagent_sessions_before": before["subagent_sessions"],
        "subagent_sessions_after": after["subagent_sessions"],
        "subagent_session_delta": _subagent_session_delta(before, after),
    }


async def _snapshot(container, tenant_key: str, session_key: str) -> dict[str, Any]:
    docs: dict[str, Any] = {}
    for name in ("USER.md", "SOUL.md", "BOUNDARIES.md"):
        content = await container.doc_repo.get(tenant_key, name)
        docs[name] = {
            "exists": content is not None,
            "chars": len(content or ""),
            "content": content or "",
        }

    tasks = await container.runtime_task_repo.list_recent(
        tenant_key=tenant_key,
        limit=100,
    )
    return {
        "docs": docs,
        "runtime_tasks": tasks,
        "image_jobs": await _image_jobs(container, tenant_key),
        "cron_jobs": await _cron_jobs(container, tenant_key),
        "session": await _session_messages(container, tenant_key, session_key),
        "subagent_sessions": {
            "skin_diary": await _session_messages(container, tenant_key, f"skin_diary:{tenant_key}"),
            "deep_report": await _session_messages(container, tenant_key, f"deep_report:{tenant_key}"),
        },
    }


def _doc_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"docs": {}}
    for name, before_doc in before.get("docs", {}).items():
        after_doc = (after.get("docs") or {}).get(name) or {}
        before_content = before_doc.get("content") or ""
        after_content = after_doc.get("content") or ""
        out["docs"][name] = {
            "changed": before_content != after_content,
            "before_chars": len(before_content),
            "after_chars": len(after_content),
        }
    return out


def _runtime_tasks_created(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    before_ids = {item.get("task_id") for item in before.get("runtime_tasks", [])}
    created = []
    for item in after.get("runtime_tasks", []):
        if item.get("task_id") not in before_ids:
            created.append(item)
    return list(reversed(created))


def _image_jobs_created(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    before_ids = {item.get("job_id") for item in before.get("image_jobs", [])}
    created = []
    for item in after.get("image_jobs", []):
        if item.get("job_id") not in before_ids:
            created.append(item)
    return list(reversed(created))


def _cron_jobs_created(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    before_ids = {item.get("id") for item in before.get("cron_jobs", [])}
    created = []
    for item in after.get("cron_jobs", []):
        if item.get("id") not in before_ids:
            created.append(item)
    return created


def _session_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    before_session = before.get("session") or {}
    after_session = after.get("session") or {}
    before_count = int(before_session.get("message_count") or 0)
    after_count = int(after_session.get("message_count") or 0)
    return {
        "message_count_before": before_count,
        "message_count_after": after_count,
        "message_count_delta": after_count - before_count,
    }


def _subagent_session_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    before_sessions = before.get("subagent_sessions") or {}
    after_sessions = after.get("subagent_sessions") or {}
    for name, before_session in before_sessions.items():
        after_session = after_sessions.get(name) or {}
        before_count = int((before_session or {}).get("message_count") or 0)
        after_count = int(after_session.get("message_count") or 0)
        out[name] = {
            "message_count_before": before_count,
            "message_count_after": after_count,
            "message_count_delta": after_count - before_count,
        }
    return out


async def _image_jobs(container, tenant_key: str) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT job_id, session_key, image_id, image_ref, focus, status,
                       external_job_id, last_error, created_at, updated_at,
                       started_at, completed_at
                FROM nb_image_analysis_jobs
                WHERE tenant_key = %s
                ORDER BY created_at DESC
                LIMIT 100
                """,
                (tenant_key,),
            )
            rows = await cur.fetchall()
    return [
        {
            "job_id": row[0],
            "session_key": row[1],
            "image_id": row[2],
            "image_ref": row[3],
            "focus": row[4],
            "status": row[5],
            "external_job_id": row[6],
            "last_error": row[7],
            "created_at": str(row[8]) if row[8] else None,
            "updated_at": str(row[9]) if row[9] else None,
            "started_at": str(row[10]) if row[10] else None,
            "completed_at": str(row[11]) if row[11] else None,
        }
        for row in rows
    ]


async def _cron_jobs(container, tenant_key: str) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT id, session_key, cron_type, cron_expr, interval_s,
                       run_at, task, status, last_run_at, created_at, updated_at
                FROM nb_cron_jobs
                WHERE tenant_key = %s
                ORDER BY created_at ASC
                LIMIT 100
                """,
                (tenant_key,),
            )
            rows = await cur.fetchall()
    return [
        {
            "id": row[0],
            "session_key": row[1],
            "cron_type": row[2],
            "cron_expr": row[3],
            "interval_s": row[4],
            "run_at": str(row[5]) if row[5] else None,
            "task": row[6],
            "status": row[7],
            "last_run_at": str(row[8]) if row[8] else None,
            "created_at": str(row[9]) if row[9] else None,
            "updated_at": str(row[10]) if row[10] else None,
        }
        for row in rows
    ]


async def _session_messages(container, tenant_key: str, session_key: str) -> dict[str, Any]:
    async with container.db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT seq, role, tool_name, message_json, created_at
                FROM nb_session_messages
                WHERE tenant_key = %s AND session_key = %s
                ORDER BY seq ASC
                """,
                (tenant_key, session_key),
            )
            rows = await cur.fetchall()

    messages = []
    for row in rows[-20:]:
        raw_message = row[3]
        parsed = None
        if raw_message:
            try:
                parsed = json.loads(raw_message) if isinstance(raw_message, str) else raw_message
            except Exception:
                parsed = None
        content = parsed.get("content") if isinstance(parsed, dict) else None
        messages.append(
            {
                "seq": row[0],
                "role": row[1],
                "tool_name": row[2],
                "content": content if isinstance(content, str) else "",
                "created_at": str(row[4]) if row[4] else None,
            }
        )

    return {
        "message_count": len(rows),
        "last_seq": rows[-1][0] if rows else None,
        "recent_messages": messages,
    }


async def _shutdown_container(container) -> None:
    for task in getattr(container, "worker_tasks", []) or []:
        task.cancel()
    if getattr(container, "worker_tasks", None):
        await asyncio.gather(*container.worker_tasks, return_exceptions=True)
    await container.db.close()


def _default_run_dir() -> Path:
    return Path("script/logs") / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one automation scenario")
    parser.add_argument("--scenario", required=True, help="Path to scenario YAML")
    parser.add_argument("--run-dir", default=None, help="Output directory")
    args = parser.parse_args()

    start = time.perf_counter()
    result = asyncio.run(
        run_scenario(
            Path(args.scenario),
            run_dir=Path(args.run_dir) if args.run_dir else None,
        )
    )
    print(f"verdict={result['verdict']} elapsed={time.perf_counter() - start:.1f}s")
    if result["verdict"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
