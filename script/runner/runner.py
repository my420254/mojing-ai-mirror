"""Scenario runner entrypoint."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from simpleclaw.core.events import DoneEvent, ErrorEvent, TextEvent
from simpleclaw.core.messages import ToolCall

from Mojing.api.container import build_container
from Mojing.api.routes.chat import _enqueue_post_turn_tasks, _ingest_uploaded_images
from Mojing.storage.memory_repo import MySQLMemory
from Mojing.tools.recall_memory import needs_memory_recall

from script.runner.assertions import evaluate_checks
from script.runner.capture import TurnCapture, wrap_all_tool_registries
from script.runner.logger import RunLogger
from script.runner.reporter import write_report

_RUNNER_LOCK = asyncio.Lock()


async def run_scenario(path: Path, *, run_dir: Path | None = None) -> dict[str, Any]:
    scenario = yaml.safe_load(path.read_text(encoding="utf-8"))
    return await run_scenario_dict(scenario, run_dir=run_dir, source=str(path))


async def run_scenario_dict(
    scenario: dict[str, Any],
    *,
    run_dir: Path | None = None,
    source: str = "inline",
    container: Any | None = None,
) -> dict[str, Any]:
    async with _RUNNER_LOCK:
        return await _run_scenario_dict(
            scenario,
            run_dir=run_dir,
            source=source,
            container=container,
        )


async def _run_scenario_dict(
    scenario: dict[str, Any],
    *,
    run_dir: Path | None = None,
    source: str = "inline",
    container: Any | None = None,
) -> dict[str, Any]:
    agent = str(scenario.get("agent") or "main").strip()
    if agent not in {"main", "skin_diary", "deep_report"}:
        raise NotImplementedError(f"Scenario runner does not support agent={agent!r}")

    run_dir = run_dir or _default_run_dir()
    scenario_id = str(scenario.get("id") or f"scenario_{datetime.now().strftime('%Y%m%d%H%M%S')}")
    log = RunLogger(run_dir / f"{scenario_id}.log")
    log.write(f"SCENARIO START {scenario_id} source={source}")

    owns_container = container is None
    if owns_container:
        _isolate_task_queue_for_runner()
        container = await build_container()
    tenant_key = scenario.get("tenant_key") or f"test_{scenario_id}_{datetime.now().strftime('%Y%m%d%H%M%S')}"
    session_key = scenario.get("session_key") or _default_session_key(agent, tenant_key)
    stage = scenario.get("initial_stage") or "novice"

    try:
        await container.tenant_state_repo.save_journey(
            tenant_key,
            {"stage": stage, "milestones": {}},
        )
        await _apply_seed(container, tenant_key=tenant_key, session_key=session_key, scenario=scenario)

        turns: list[dict[str, Any]] = []
        for index, turn in enumerate(scenario.get("turns") or [], start=1):
            result = await _run_turn(
                container,
                agent=agent,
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
            "scenario": scenario_id,
            "agent": agent,
            "tenant_key": tenant_key,
            "session_key": session_key,
            "verdict": verdict,
            "turns": turns,
        }
        report_path = write_report(run_dir, output)
        output["report_path"] = str(report_path)
        log.write(f"SCENARIO END {scenario_id} verdict={verdict} report={report_path}")
        return output
    finally:
        if owns_container:
            await _shutdown_container(container)


def _default_session_key(agent: str, tenant_key: str) -> str:
    if agent == "main":
        return f"main:{tenant_key}"
    if agent == "skin_diary":
        return f"skin_diary:{tenant_key}"
    if agent == "deep_report":
        return f"deep_report:{tenant_key}"
    return f"{agent}:{tenant_key}"


def _isolate_task_queue_for_runner() -> None:
    """Use an in-process task queue by default so scenario runs are deterministic."""
    use_redis = os.getenv("SCENARIO_RUNNER_USE_REDIS", "").strip().lower()
    if use_redis in {"1", "true", "yes", "on"}:
        return
    os.environ["REDIS_URL"] = ""


async def _apply_seed(container, *, tenant_key: str, session_key: str, scenario: dict[str, Any]) -> None:
    seed = scenario.get("seed") or {}
    if not isinstance(seed, dict):
        return

    docs = seed.get("docs") or {}
    if isinstance(docs, dict):
        for name, content in docs.items():
            await container.doc_repo.set(tenant_key, str(name), str(content or ""))

    for item in seed.get("memories") or []:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source") or "main")
        topic = str(item.get("topic") or "seed")
        content = str(item.get("content") or "")
        if content:
            await MySQLMemory(container.db, tenant_key, source=source).store(
                topic,
                content,
                description=str(item.get("description") or ""),
            )

    if seed.get("skin_profile"):
        await _seed_skin_profile(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            spec=seed.get("skin_profile"),
        )

    if seed.get("skin_diary_result"):
        await _seed_skin_diary_result(
            container,
            tenant_key=tenant_key,
            spec=seed.get("skin_diary_result"),
        )

    images = seed.get("images") or seed.get("image_jobs") or []
    if isinstance(images, (str, dict)):
        images = [images]
    for item in images:
        await _seed_image_job(container, tenant_key=tenant_key, session_key=session_key, spec=item)

    if seed.get("deep_report"):
        await _seed_deep_report(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            spec=seed.get("deep_report"),
        )


async def _seed_skin_profile(container, *, tenant_key: str, session_key: str, spec: Any) -> None:
    spec = spec if isinstance(spec, dict) else {}
    now = _now()
    image_url = str(spec.get("image_url") or "https://example.test/seed-face.jpg")
    skin_attribute = spec.get("skin_attribute") or {
        "stage": {"name": "年轻肌"},
        "toneType": {"name": "暖调二白"},
        "oilType": {"name": "混合性皮肤"},
    }
    signals = spec.get("signals") or [
        {
            "name": "PIH黑痘印",
            "code": "post_acne_hyperpigmentation",
            "regions": ["左面颊", "右面颊"],
            "careSuggestions": ["淡印", "防晒", "减少摩擦"],
        },
        {
            "name": "轻微泛红",
            "code": "redness",
            "regions": ["左面颊"],
            "careSuggestions": ["屏障修护", "减少刺激"],
        },
    ]
    advantages = spec.get("advantages") or ["轮廓紧致", "胶原充足"]

    async with container.db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO nb_tenant_skin_profiles
                    (tenant_key, session_key, message_id, image_url, analysis_id,
                     skin_attribute_json, overall_state, advantages_json, signals_json,
                     sync_status, sync_reason, synced_to_user_doc_at, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    tenant_key,
                    session_key,
                    str(spec.get("message_id") or ""),
                    image_url,
                    str(spec.get("analysis_id") or hashlib.md5(image_url.encode("utf-8")).hexdigest()),
                    json.dumps(skin_attribute, ensure_ascii=False),
                    str(spec.get("overall_state") or "整体稳定，重点关注脸颊泛红与痘印。"),
                    json.dumps(advantages, ensure_ascii=False),
                    json.dumps(signals, ensure_ascii=False),
                    str(spec.get("sync_status") or "synced"),
                    str(spec.get("sync_reason") or "scenario_seed"),
                    now,
                    now,
                    now,
                ),
            )

    if not await container.doc_repo.get(tenant_key, "USER.md"):
        await container.doc_repo.set(
            tenant_key,
            "USER.md",
            "# 用户画像\n\n## Learned Skin Profile\n\n"
            "- 肤龄阶段：年轻肌\n"
            "- 肤色调：暖调二白\n"
            "- 肤质：混合性皮肤\n"
            "- 主要肤况：PIH黑痘印、轻微泛红\n"
            "- 问题分布：左面颊、右面颊\n"
            "- 皮肤总评：整体稳定，重点关注脸颊泛红与痘印。\n"
            "- 皮肤优势：轮廓紧致、胶原充足\n"
            "- 护理关注点：屏障修护、淡印、防晒\n"
            f"- 最近图片建档时间：{now[:10]}\n",
        )


async def _seed_skin_diary_result(container, *, tenant_key: str, spec: Any) -> None:
    spec = spec if isinstance(spec, dict) else {}
    now = _now()
    await container.skin_diary_result_repo.create_result(
        tenant_key=tenant_key,
        analyzed_at=str(spec.get("analyzed_at") or now),
        create_time=str(spec.get("create_time") or now),
        state=str(spec.get("state") or "stable"),
        summary=str(spec.get("summary") or "最近皮肤整体稳定，重点关注保湿和防晒。"),
        chips=list(spec.get("chips") or [{"label": "稳定", "tone": "neutral"}]),
        morning_steps=list(spec.get("morning_steps") or [{"title": "温和清洁", "detail": "避免过度清洁"}]),
        evening_steps=list(spec.get("evening_steps") or [{"title": "保湿修护", "detail": "面霜薄涂"}]),
        raw_output=dict(spec.get("raw_output") or {"source": "scenario_seed"}),
        creator="scenario_seed",
    )


async def _seed_image_job(container, *, tenant_key: str, session_key: str, spec: Any) -> None:
    if isinstance(spec, str):
        image_ref = spec
        status = "user_md_synced"
    elif isinstance(spec, dict):
        image_ref = str(spec.get("image_ref") or spec.get("url") or "https://example.test/seed-face.jpg")
        status = str(spec.get("status") or "user_md_synced")
    else:
        image_ref = "https://example.test/seed-face.jpg"
        status = "user_md_synced"
    await container.image_repo.create_job(
        tenant_key=tenant_key,
        session_key=session_key,
        image_ref=image_ref,
        focus="image_full",
        status=status,
    )


async def _seed_deep_report(container, *, tenant_key: str, session_key: str, spec: Any) -> None:
    spec = spec if isinstance(spec, dict) else {}
    now = _now()
    report_id = str(spec.get("report_id") or f"seed_{hashlib.md5((tenant_key + now).encode()).hexdigest()[:16]}")
    overview = {"summary": str(spec.get("overview") or "屏障状态略弱，需减少刺激并加强修护。")}
    decode = {"summary": str(spec.get("decode") or "主要关注泛红、干燥和痘印。")}
    secret = {"steps": [{"name": "温和修护", "detail": "洁面后保湿，白天防晒。"}]}
    track = {"items": [{"name": "泛红", "trend": "观察中"}]}
    async with container.db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO nb_slow_model_reports
                    (report_id, user_id, session_id, status, model_name, model_version,
                     trace_id, overview_json, decode_json, secret_json, track_json,
                     raw_input_json, summary, creator, create_time, updater, update_time)
                VALUES (%s, %s, %s, %s, 'scenario', 'seed', %s, %s, %s, %s, %s, %s, %s,
                        'scenario_seed', %s, 'scenario_seed', %s)
                ON DUPLICATE KEY UPDATE
                    status=VALUES(status), overview_json=VALUES(overview_json),
                    decode_json=VALUES(decode_json), summary=VALUES(summary),
                    update_time=VALUES(update_time)
                """,
                (
                    report_id,
                    tenant_key,
                    session_key,
                    str(spec.get("status") or "done"),
                    report_id,
                    json.dumps(overview, ensure_ascii=False),
                    json.dumps(decode, ensure_ascii=False),
                    json.dumps(secret, ensure_ascii=False),
                    json.dumps(track, ensure_ascii=False),
                    json.dumps({"source": "scenario_seed"}, ensure_ascii=False),
                    str(spec.get("summary") or overview["summary"]),
                    now,
                    now,
                ),
            )


async def _run_turn(
    container,
    *,
    agent: str,
    tenant_key: str,
    session_key: str,
    turn: dict[str, Any],
    index: int,
    default_wait_s: float,
) -> dict[str, Any]:
    if turn.get("tool"):
        return await _run_tool_turn(
            container,
            agent=agent,
            tenant_key=tenant_key,
            session_key=session_key,
            turn=turn,
            index=index,
            default_wait_s=default_wait_s,
        )
    if agent == "main":
        return await _run_main_turn(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            turn=turn,
            index=index,
            default_wait_s=default_wait_s,
        )
    return await _run_subagent_turn(
        container,
        tenant_key=tenant_key,
        session_key=session_key,
        turn=turn,
        index=index,
        default_wait_s=default_wait_s,
    )


async def _run_tool_turn(
    container,
    *,
    agent: str,
    tenant_key: str,
    session_key: str,
    turn: dict[str, Any],
    index: int,
    default_wait_s: float,
) -> dict[str, Any]:
    spec = turn.get("tool") or {}
    if isinstance(spec, str):
        tool_name = spec
        arguments: dict[str, Any] = {}
    else:
        tool_name = str(spec.get("name") or "")
        arguments = dict(spec.get("arguments") or {})
    message = str(turn.get("user") or arguments.get("query") or f"[tool] {tool_name}")
    media = list(turn.get("media") or [])
    phase = turn.get("phase") or "tool"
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

    registry = _build_tool_registry_for_agent(
        container,
        agent=agent,
        tenant_key=tenant_key,
        session_key=session_key,
        query=message,
        media=media,
    )

    capture = TurnCapture()
    restore = wrap_all_tool_registries(capture)
    error: str | None = None
    try:
        result = await registry.execute(
            ToolCall(
                id=str((spec.get("id") if isinstance(spec, dict) else "") or f"scenario_{index}"),
                name=tool_name,
                arguments=arguments,
            )
        )
        capture.mark_first_token()
        capture.mark_done()
        reply = str(getattr(result, "content", "") or "")
    except Exception as exc:
        error = str(exc)
        capture.mark_done()
        reply = ""
    finally:
        restore()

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

    return _build_turn_result(
        index=index,
        message=message,
        phase=phase,
        measure=measure,
        reply=reply,
        error=error,
        capture=capture,
        before=before,
        after=after,
    )


def _build_tool_registry_for_agent(
    container,
    *,
    agent: str,
    tenant_key: str,
    session_key: str,
    query: str,
    media: list[str],
):
    if agent == "main":
        registry = container.main_agent.make_tool_registry(
            tenant_key,
            stage="explore",
        )
    else:
        subagent = container.subagent_store.find_subagent(session_key)
        if subagent is None:
            raise ValueError(f"No subagent registered for session_key={session_key!r}")
        registry = subagent.make_tool_registry(tenant_key)

    registry.set_runtime_services(container.runtime)
    for tool in registry.tools:
        if hasattr(tool, "set_context"):
            tool.set_context(
                tenant_key=tenant_key,
                session_key=session_key,
                origin_session_key=f"main:{tenant_key}",
                query=query,
                media=media,
                message_id=None,
            )
    return registry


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
    restore = wrap_all_tool_registries(capture)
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
        "skin_diary_results_created": _skin_diary_results_created(before, after),
        "skin_diary_results_before": before["skin_diary_results"],
        "skin_diary_results_after": after["skin_diary_results"],
    }


def _build_turn_result(
    *,
    index: int,
    message: str,
    phase: str,
    measure: bool,
    reply: str,
    error: str | None,
    capture: TurnCapture,
    before: dict[str, Any],
    after: dict[str, Any],
) -> dict[str, Any]:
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
        "skin_diary_results_created": _skin_diary_results_created(before, after),
        "skin_diary_results_before": before["skin_diary_results"],
        "skin_diary_results_after": after["skin_diary_results"],
    }


async def _run_subagent_turn(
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

    capture = TurnCapture()
    restore = wrap_all_tool_registries(capture)
    reply_parts: list[str] = []
    error: str | None = None

    async def _on_token(token: str) -> None:
        capture.mark_first_token()
        reply_parts.append(token)

    try:
        reply = await container.subagent_store.run_turn(
            session_key=session_key,
            tenant_key=tenant_key,
            message=message,
            on_token=_on_token,
            media=media,
            message_id=None,
            origin_session_key=f"main:{tenant_key}",
        )
        capture.mark_done()
    except Exception as exc:
        error = str(exc)
        capture.mark_done()
        reply = "".join(reply_parts)
    finally:
        restore()

    if not reply:
        reply = "".join(reply_parts)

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
        "skin_diary_results_created": _skin_diary_results_created(before, after),
        "skin_diary_results_before": before["skin_diary_results"],
        "skin_diary_results_after": after["skin_diary_results"],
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
        "skin_diary_results_created": _skin_diary_results_created(before, after),
        "skin_diary_results_before": before["skin_diary_results"],
        "skin_diary_results_after": after["skin_diary_results"],
    }


async def _snapshot(container, tenant_key: str, session_key: str) -> dict[str, Any]:
    docs: dict[str, Any] = {}
    for name in ("USER.md", "SOUL.md", "BOUNDARIES.md", "SKIN_DIARY_TODO.md"):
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
        "skin_diary_results": await _skin_diary_results(container, tenant_key),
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


def _skin_diary_results_created(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    before_ids = {item.get("id") for item in before.get("skin_diary_results", [])}
    created = []
    for item in after.get("skin_diary_results", []):
        if item.get("id") not in before_ids:
            created.append(item)
    return list(reversed(created))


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


async def _skin_diary_results(container, tenant_key: str) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT id, state, summary, analyzed_at, create_time, creator
                FROM nb_skin_diary_results
                WHERE tenant_key = %s AND deleted = 0
                ORDER BY COALESCE(create_time, analyzed_at) DESC
                LIMIT 100
                """,
                (tenant_key,),
            )
            rows = await cur.fetchall()
    return [
        {
            "id": row[0],
            "state": row[1],
            "summary": row[2],
            "analyzed_at": str(row[3]) if row[3] else None,
            "create_time": str(row[4]) if row[4] else None,
            "creator": row[5],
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


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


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
