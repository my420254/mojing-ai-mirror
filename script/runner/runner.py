"""Scenario runner entrypoint."""

from __future__ import annotations

import argparse
import asyncio

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - local runner is POSIX in our dev env
    fcntl = None

import yaml
from loguru import logger

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from simpleclaw.core.events import DoneEvent, ErrorEvent, TextEvent, ToolResultEvent
from simpleclaw.core.loop import _build_user_content
from simpleclaw.core.messages import AssistantMessage, MediaRef, ToolCall, UserMessage
from simpleclaw.context import AttentionPacket
from simpleclaw.runtime.items import (
    RuntimeContentBlock,
    RuntimeFunctionCallItem,
    RuntimeFunctionOutputItem,
    RuntimeInputItem,
    RuntimeMessageItem,
)

from Mojing.api.composition import build_container
from Mojing.agent.shared.capabilities import capabilities_from_device_context
from Mojing.agent.main.first_token import (
    _build_shared_context,
    _infer_agent_lane,
    _normalize_agent_lane,
    build_first_token_continuation_instruction,
    build_first_token_user_message,
    join_first_token_reply,
)
from Mojing.api.routes.chat import (
    _record_uploaded_images,
)
from Mojing.api.turn_runner import (
    _resolve_opener_text,
)
from Mojing.runtime.post_turn import enqueue_post_turn_tasks
from Mojing.runtime.turn_facts import collect_turn_facts
from Mojing.runtime.obligations import (
    DEPENDENCY_CABINET_PRODUCT_RESEARCH_SUCCEEDED,
    dispatch_obligations_for_dependency,
)
from Mojing.storage.memory_repo import AgentMemory
from Mojing.tools.image_tools import build_image_analysis_envelope
from Mojing.tools.device_command import DeviceCommandTool, normalize_device_command
from simpleclaw.tools.base import ToolResult

from simpleclaw.dream import DreamAdmissionContext, DreamCandidate
from Mojing.subagent.dream.signals import memory_ledger_applied_signal

from script.runner.memory_snapshot import render_memory_snapshot_md
from script.runner.assertions import CheckResult, evaluate_observable_checks
from script.runner.capture import TurnCapture, wrap_all_tool_registries, wrap_tool_registry
from script.runner.logger import RunLogger
from script.runner.memory_watch import install_memory_watch
from script.runner.dream_watch import install_dream_watch
from script.runner.reporter import write_report
from script.runner.snapshot_observer import ScenarioSnapshotObserver, SnapshotField

_RUNNER_LOCK = asyncio.Lock()


@asynccontextmanager
async def _main_session_turn_guard(container, session_key: str):
    """Keep runner direct loop serialized with production session/activation locks."""
    session_lock = container.sessions.get_lock(session_key)
    await session_lock.acquire()
    scheduler = getattr(getattr(container, "main_session_ingress", None), "scheduler", None)
    set_busy = getattr(scheduler, "_set_busy", None)
    if set_busy is not None:
        await set_busy(session_key, True)
    try:
        yield
    finally:
        if set_busy is not None:
            await set_busy(session_key, False)
        session_lock.release()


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

    scenario_id = str(scenario.get("id") or f"scenario_{datetime.now().strftime('%Y%m%d%H%M%S')}")
    run_dir = run_dir or _default_run_dir(scenario_id)
    log = RunLogger(run_dir / f"{scenario_id}.log")
    log.write(f"SCENARIO START {scenario_id} source={source}")

    tenant_key = scenario.get("tenant_key") or _default_tenant_key(scenario_id)
    session_key = scenario.get("session_key") or _default_session_key(agent, tenant_key)
    stage = scenario.get("initial_stage") or "novice"
    default_prompt_surface, default_device_id, default_device_code = _resolve_device_context(scenario)
    owns_container = container is None
    if owns_container:
        try:
            _isolate_task_queue_for_runner()
            container = await build_container()
            await container.start()
        except BaseException as exc:
            error = _exception_summary(exc)
            log.write(
                f"SCENARIO ABORT {scenario_id} turn=- "
                f"phase=container_startup error={error}"
            )
            _write_scenario_failure_artifacts(
                run_dir,
                log=log,
                scenario_id=scenario_id,
                agent=agent,
                tenant_key=tenant_key,
                session_key=session_key,
                failure_phase="container_startup",
                error=error,
                turns=[],
            )
            if container is not None:
                try:
                    log.write("CONTAINER SHUTDOWN START")
                    await _shutdown_container(container)
                    log.write("CONTAINER SHUTDOWN END")
                except BaseException as shutdown_exc:
                    log.write(
                        "CONTAINER SHUTDOWN FAILED "
                        f"error={_exception_summary(shutdown_exc)}"
                    )
            raise

    restore_device_command = _install_device_command_mock(default_prompt_surface, scenario)
    memory_watch = None
    dream_watch = None
    active_turn_index: int | None = None
    snapshot_observer = ScenarioSnapshotObserver.from_env()
    failure_phase = "scenario_setup"
    turns: list[dict[str, Any]] = []

    try:
        await container.tenant_state_repo.save_journey(
            tenant_key,
            {"stage": stage, "milestones": {}},
        )
        await _apply_seed(container, tenant_key=tenant_key, session_key=session_key, scenario=scenario)
        # seed 之后再装监控钩子，seed 写入不计入 memory 变化
        memory_watch = install_memory_watch(log, tenant_key=tenant_key)
        dream_watch = install_dream_watch(log, tenant_key=tenant_key)
        await _start_scenario_session_listeners(
            container,
            tenant_key=tenant_key,
            default_session_key=session_key,
            scenario=scenario,
        )

        failure_phase = "turn_execution"
        for index, turn in enumerate(scenario.get("turns") or [], start=1):
            active_turn_index = index
            if turn.get("media"):
                turn = {**turn, "media": _resolve_mock_refs(turn.get("media"), scenario)}
            turn_agent = str(turn.get("agent") or agent).strip()
            if turn_agent not in {"main", "skin_diary", "deep_report"}:
                raise NotImplementedError(f"Scenario runner does not support turn agent={turn_agent!r}")
            turn_session_key = _resolve_turn_session_key(
                turn.get("session_key"),
                agent=turn_agent,
                tenant_key=tenant_key,
                default=session_key if turn_agent == agent else None,
            )
            # 更新 turn 指针：本 turn（含其等待窗口）内发生的 memory 写入归属于该 turn
            if turn.get("scenario_action"):
                sa = turn.get("scenario_action")
                action_name = str(sa.get("name") if isinstance(sa, dict) else sa).strip()
                phase_tag = "dream" if action_name == "run_dream_now" else f"{index}:scenario_action"
                memory_watch.set_phase(phase_tag)
                dream_watch.set_phase(phase_tag)
            else:
                memory_watch.set_phase(str(index))
                dream_watch.set_phase(str(index))
            log.write(
                f"TURN {index} START phase={turn.get('phase') or 'measured'} "
                f"agent={turn_agent} session={turn_session_key}"
            )
            turn_execution_error: str | None = None
            try:
                result = await _run_turn(
                    container,
                    agent=turn_agent,
                    tenant_key=tenant_key,
                    session_key=turn_session_key,
                    turn=turn,
                    index=index,
                    default_wait_s=float(scenario.get("wait_side_effects_s") or 0),
                    default_prompt_surface=default_prompt_surface,
                    default_device_id=default_device_id,
                    default_device_code=default_device_code,
                    snapshot_observer=snapshot_observer,
                )
            except Exception as exc:
                turn_execution_error = f"{type(exc).__name__}: {exc}"
                logger.exception(
                    "scenario.turn.failed idx={} tenant={} session={} err={}",
                    index,
                    tenant_key,
                    turn_session_key,
                    turn_execution_error,
                )
                result = _failed_turn_result(
                    index=index,
                    turn=turn,
                    error=turn_execution_error,
                )
            result.setdefault("agent", turn_agent)
            result.setdefault("session_key", turn_session_key)
            snapshot_errors = list(result.get("snapshot_errors") or [])
            hard, hard_unavailable = evaluate_observable_checks(
                turn.get("hard_assertions"),
                result,
                snapshot_errors=snapshot_errors,
            )
            soft, soft_unavailable = evaluate_observable_checks(
                turn.get("soft_checks"),
                result,
                snapshot_errors=snapshot_errors,
            )
            hard.extend(hard_unavailable)
            soft.extend(soft_unavailable)
            if turn_execution_error:
                hard.append(CheckResult("turn_execution", False, turn_execution_error))
            if snapshot_errors:
                soft.append(CheckResult(
                    "snapshot_observation",
                    False,
                    f"degraded_stages={[item.get('stage') for item in snapshot_errors]}",
                ))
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
            for item in _session_delta_assistant_log_lines(result):
                log.write(item)
            for item in snapshot_errors:
                log.write(
                    "  SNAPSHOT DEGRADED phase={phase} stage={stage} type={error_type} "
                    "stale={stale} skipped={skipped}".format(
                        phase=item.get("phase"),
                        stage=item.get("stage"),
                        error_type=item.get("error_type"),
                        stale=item.get("stale"),
                        skipped=item.get("skipped"),
                    )
                )
            if "skin_before" in result:
                # dream 合并前后 skin 条目数；delta<0 = 多条冗余被收敛
                log.write(
                    "DREAM MERGE turn={idx} skin_before={b} skin_after={a} delta={d}".format(
                        idx=index,
                        b=result.get("skin_before"),
                        a=result.get("skin_after"),
                        d=result.get("skin_merge_delta"),
                    )
                )
            if result["verdict"] == "FAIL":
                for item in result["hard_assertions"]:
                    if not item["passed"]:
                        log.write(f"  FAIL {item['name']} {item['detail']}")
            try:
                _write_turn_artifacts(
                    run_dir,
                    {
                        "scenario": scenario_id,
                        "agent": agent,
                        "tenant_key": tenant_key,
                        "session_key": session_key,
                        "verdict": "RUNNING",
                        "turns": turns,
                    },
                )
            except Exception as exc:
                log.write(f"TURN ARTIFACTS FAILED turn={index} error={exc}")
            active_turn_index = None

        failure_phase = "finalization"
        memory_watch.set_phase("after_turns")
        dream_watch.set_phase("after_turns")
        log.write(memory_watch.summary_line())

        verdict = "PASS" if all(t["verdict"] == "PASS" for t in turns) else "FAIL"
        output = {
            "scenario": scenario_id,
            "agent": agent,
            "tenant_key": tenant_key,
            "session_key": session_key,
            "verdict": verdict,
            "turns": turns,
        }
        _write_turn_artifacts(run_dir, output)
        report_output = _compact_report_output(output)
        report_path = write_report(run_dir, report_output)
        output["report_path"] = str(report_path)
        report_output["report_path"] = str(report_path)
        try:
            snapshot_md = render_memory_snapshot_md(
                scenario_id=scenario_id,
                tenant_key=tenant_key,
                entries=await _memory_entries(container, tenant_key),
                ledgers=await _memory_ledgers(container, tenant_key),
                artifacts=await _dream_artifacts(container, tenant_key),
            )
            (run_dir / f"{scenario_id}.memory.md").write_text(snapshot_md, encoding="utf-8")
        except Exception as exc:
            log.write(f"MEMORY SNAPSHOT FAILED {exc}")
        log.write(f"SCENARIO END {scenario_id} verdict={verdict} report={report_path}")
        return report_output
    except BaseException as exc:
        error = _exception_summary(exc)
        log.write(
            f"SCENARIO ABORT {scenario_id} turn={active_turn_index or '-'} "
            f"phase={failure_phase} error={error}"
        )
        _write_scenario_failure_artifacts(
            run_dir,
            log=log,
            scenario_id=scenario_id,
            agent=agent,
            tenant_key=tenant_key,
            session_key=session_key,
            failure_phase=failure_phase,
            error=error,
            turns=turns,
        )
        raise
    finally:
        if memory_watch is not None:
            memory_watch.uninstall()
        if dream_watch is not None:
            dream_watch.uninstall()
        if restore_device_command is not None:
            restore_device_command()
        if owns_container:
            log.write("CONTAINER SHUTDOWN START")
            await _shutdown_container(container)
            log.write("CONTAINER SHUTDOWN END")


def _default_session_key(agent: str, tenant_key: str) -> str:
    if agent == "main":
        return f"main:{tenant_key}"
    if agent == "skin_diary":
        return f"skin_diary:{tenant_key}"
    if agent == "deep_report":
        return f"deep_report:{tenant_key}"
    return f"{agent}:{tenant_key}"


def _failed_turn_result(*, index: int, turn: dict[str, Any], error: str) -> dict[str, Any]:
    phase = str(turn.get("phase") or "measured")
    return {
        "turn": index,
        "user": str(turn.get("user") or ""),
        "media": list(turn.get("media") or []),
        "phase": phase,
        "measure": bool(turn.get("measure", phase == "measured")),
        "reply": "",
        "first_token_reply": "",
        "first_token_status": "",
        "first_token_detail": "",
        "main_reply": "",
        "error": error,
        "ttft_ms": 0,
        "total_ms": 0,
        "tools_called": [],
        "tools": [],
        "prompt_captures": [],
        "attention_captures": [],
        "runtime_tasks_created": [],
        "image_jobs_created": [],
        "cron_jobs_created": [],
        "memory_entries": [],
        "memory_ledgers": [],
        "dream_artifacts": [],
        "dream_artifacts_created": [],
        "snapshot_errors": [],
    }


def _default_tenant_key(scenario_id: str) -> str:
    """Generate a short test tenant key for external-service compatibility."""
    raw = f"{scenario_id}:{time.time_ns()}"
    digest = hashlib.blake2b(raw.encode("utf-8"), digest_size=4).hexdigest()
    return f"test_{digest}"


def _resolve_device_context(scenario: dict[str, Any]) -> tuple[str, Any, Any]:
    """从 scenario 推导 (prompt_surface, device_id, device_code)，对齐线上语义。

    线上 `/agent/ingress` 通过 prompt_surface 与 device_id/device_code 表达硬件上下文。
    device 场景 YAML 也照此约定书写，因此这里：
    - prompt_surface：显式 `prompt_surface` 优先；否则当 agent_ingress 带设备上下文时推断为 device。
    - device_id/device_code：先看顶层，再回落到 `custom` 块。
    """
    custom = scenario.get("custom")
    if not isinstance(custom, dict):
        custom = {}

    explicit_surface = str(scenario.get("prompt_surface") or "").strip().lower()
    if explicit_surface:
        surface = explicit_surface
    else:
        protocol = str(scenario.get("protocol") or "").strip().lower()
        endpoint = str(scenario.get("endpoint") or "").strip().lower()
        is_device_entry = (
            protocol == "agent_ingress_device"
            or (
                protocol == "agent_ingress"
                or endpoint == "/agent/ingress"
            )
            and (
                scenario.get("device_id")
                or scenario.get("device_code")
                or scenario.get("custom", {}).get("device_id")
                or scenario.get("custom", {}).get("device_code")
            )
        )
        surface = "device" if is_device_entry else "app"

    device_id = (
        scenario.get("device_id")
        or scenario.get("deviceId")
        or custom.get("device_id")
        or custom.get("deviceId")
    )
    device_code = (
        scenario.get("device_code")
        or scenario.get("deviceCode")
        or custom.get("device_code")
        or custom.get("deviceCode")
    )
    return surface, device_id, device_code


def _resolve_mock_refs(value: Any, scenario: dict[str, Any]) -> Any:
    """把字符串里的 `{mock.<dotted.path>}` 占位符替换成 scenario `mock` 块里的真实值。

    例如 turn 的 `media: ["{mock.photo_url}"]` 会被换成 `mock.photo_url` 的真实 URL，
    让模型在 Phase-2 真正收到可读取的图片，而不是字面占位符。
    """
    mock = scenario.get("mock")
    if not isinstance(mock, dict):
        return value

    def _lookup(path: str) -> Any:
        node: Any = mock
        for key in path.split("."):
            if isinstance(node, dict) and key in node:
                node = node[key]
            else:
                return None
        return node

    def _sub_str(text: str) -> str:
        def _repl(m: "re.Match[str]") -> str:
            resolved = _lookup(m.group(1))
            return str(resolved) if resolved is not None else m.group(0)
        return re.sub(r"\{mock\.([\w.]+)\}", _repl, text)

    if isinstance(value, str):
        return _sub_str(value)
    if isinstance(value, list):
        return [_resolve_mock_refs(item, scenario) for item in value]
    return value


def _install_device_command_mock(prompt_surface: str, scenario: dict[str, Any] | None = None):
    """把 device_command 工具改成 mock 成功，避免无真实硬件的 device 场景调用 HotGo。

    离线 runner 不打真实硬件，但 `capture_photo` mock 必须对齐真实 `DeviceCommandTool`
    的工具结果契约：返回 `photo_ready` / `photo_failed` / `photo_timeout`，不能造一个线上
    没有的中间态。默认模拟正常 15s 窗口内回图，其余设备指令返回 `action=executed` 成功。
    只在 device 表面安装；非 device 场景返回 None（app 表面本就没有设备工具）。
    """
    if str(prompt_surface or "").strip().lower() != "device":
        return None

    scenario = scenario or {}
    scenario_mock = scenario.get("mock") if isinstance(scenario.get("mock"), dict) else {}
    capture_mock = scenario_mock.get("capture_photo") if isinstance(scenario_mock.get("capture_photo"), dict) else {}
    capture_action = str(capture_mock.get("action") or "photo_ready").strip()
    if capture_action not in {"photo_ready", "photo_failed", "photo_timeout"}:
        capture_action = "photo_ready"
    capture_photo_url = str(
        capture_mock.get("photo_url")
        or scenario_mock.get("photo_url")
        or "https://example.test/mock-device-photo.jpg"
    ).strip()

    original_execute = DeviceCommandTool.execute
    capture_call_index = 0

    async def _mock_execute(self, command: str = "", params: dict[str, Any] | None = None) -> ToolResult:
        nonlocal capture_call_index
        normalized_command, normalized_params = normalize_device_command(command, params)
        if normalized_command == "capture_photo":
            capture_call_index += 1
            command_id = f"agent_mock_{capture_call_index}"
            status = {
                "photo_ready": "ack_success",
                "photo_failed": "ack_failed",
                "photo_timeout": "timeout",
            }[capture_action]
            payload = {
                "ok": capture_action == "photo_ready",
                "action": capture_action,
                "status": status,
                "command_id": command_id,
                "command": normalized_command,
                "params": normalized_params,
            }
            if capture_action == "photo_ready":
                payload.update({
                    "photo_url": capture_photo_url,
                    "message_focus": (
                        "照片已经返回。不要再次调用 capture_photo；"
                        "请基于随工具结果返回的图片继续分析。"
                    ),
                })
            elif capture_action == "photo_failed":
                payload.update({
                    "error": str(capture_mock.get("reason") or "mock_photo_failed"),
                    "message_focus": (
                        "硬件已经明确返回拍照失败。请自然告诉用户这张没拍下来，"
                        "不要说已经拍好，也不要调用 analyze_image。若这是首次失败可轻量重试；"
                        "若用户本轮是在重试或前文已失败过，请改用手机清晰面部照兜底。"
                    ),
                })
            else:
                payload.update({
                    "status": "timeout",
                    "timeout_s": float(capture_mock.get("timeout_s") or 15.0),
                    "message_focus": (
                        "拍照动作已触发，但图片没有在等待窗口内返回。"
                        "请自然告诉用户这张图片暂时没回来，需要重新拍照；"
                        "不要再次调用 capture_photo。"
                    ),
                })
            media = []
            if capture_action == "photo_ready" and capture_photo_url:
                media.append(
                    MediaRef(
                        type="image",
                        url=capture_photo_url,
                        media_id=command_id,
                        source="scenario.device_command.capture_photo",
                    )
                )
            result = ToolResult(
                content=json.dumps(payload, ensure_ascii=False),
                media=media,
                ok=capture_action == "photo_ready",
            )
            return await self._finalize_capture_result(result)
        else:
            message_focus = "设备指令已经执行成功。请用自然简短的话告诉用户已经弄好了。"
            action = "executed"
        payload = {
            "ok": True,
            "action": action,
            "status": "ack_success",
            "command_id": "agent_mock_command",
            "command": normalized_command,
            "params": normalized_params,
            "message_focus": message_focus,
        }
        return ToolResult(content=json.dumps(payload, ensure_ascii=False))

    DeviceCommandTool.execute = _mock_execute

    def _restore() -> None:
        DeviceCommandTool.execute = original_execute

    return _restore


def _resolve_turn_session_key(
    raw: Any,
    *,
    agent: str,
    tenant_key: str,
    default: str | None = None,
) -> str:
    if raw:
        return str(raw).replace("{tenant_key}", str(tenant_key))
    return default or _default_session_key(agent, tenant_key)


def _isolate_task_queue_for_runner() -> None:
    """Use an in-process task queue by default so scenario runs are deterministic."""
    use_redis = os.getenv("SCENARIO_RUNNER_USE_REDIS", "").strip().lower()
    if use_redis in {"1", "true", "yes", "on"}:
        return
    os.environ["RUNTIME_TASK_REDIS_URL"] = ""
    os.environ["REDIS_URL"] = ""


async def _apply_seed(container, *, tenant_key: str, session_key: str, scenario: dict[str, Any]) -> None:
    seed = scenario.get("seed") or {}
    if not isinstance(seed, dict):
        return

    if seed.get("from_snapshot"):
        await _seed_from_snapshot(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            spec=seed.get("from_snapshot"),
        )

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
            await AgentMemory(container.db, tenant_key, source=source).store(
                topic,
                content,
                description=str(item.get("description") or ""),
                memory_type=str(item.get("memory_type") or "chitchat"),
            )

    if seed.get("skin_profile"):
        await _seed_skin_profile(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            spec=seed.get("skin_profile"),
        )

    skin_profiles = seed.get("skin_profiles") or []
    if isinstance(skin_profiles, dict):
        skin_profiles = [skin_profiles]
    for item in skin_profiles:
        await _seed_skin_profile(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            spec=item,
        )

    if seed.get("memory_ledger"):
        await _seed_memory_ledger(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            spec=seed.get("memory_ledger"),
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

    cabinet_products = seed.get("skincare_cabinet_products") or []
    if isinstance(cabinet_products, dict):
        cabinet_products = [cabinet_products]
    for item in cabinet_products:
        await _seed_skincare_cabinet_product(container, tenant_key=tenant_key, spec=item)


async def _seed_from_snapshot(container, *, tenant_key: str, session_key: str, spec: Any) -> None:
    """Clone a real tenant snapshot into this runner's isolated test tenant."""
    if not isinstance(spec, dict):
        raise ValueError("seed.from_snapshot must be an object")

    src_tenant = _first_seed_text(
        spec,
        "tenant",
        "tenant_id",
        "tenantId",
        "tenantid",
        "src_tenant",
        "tenant_key",
        "user",
        "user_id",
        "userId",
        "userid",
    )
    src_session = _first_seed_text(
        spec,
        "session",
        "session_id",
        "sessionId",
        "sessionid",
        "src_session",
        "session_key",
    )
    src_session = _normalize_source_session_key(src_session)
    cutoff_raw = _first_seed_value(spec, "msg_seq_cutoff", "msgSeqCutoff", "seq_cutoff", "cutoff")
    snapshot_at = _normalize_snapshot_at(
        _first_seed_text(spec, "snapshot_at", "snapshotAt", "snapshot_time", "snapshotTime")
    )

    if not src_tenant:
        raise ValueError("seed.from_snapshot requires tenant")
    if not src_session:
        raise ValueError("seed.from_snapshot requires session")
    if cutoff_raw is None:
        if not snapshot_at:
            raise ValueError("seed.from_snapshot requires msg_seq_cutoff or snapshot_at")
        msg_seq_cutoff = await _resolve_snapshot_cutoff(
            container.db,
            src_tenant=src_tenant,
            src_session=src_session,
            snapshot_at=snapshot_at,
            inclusive=_seed_bool(spec.get("include_snapshot_message", False)),
        )
    else:
        try:
            msg_seq_cutoff = int(cutoff_raw)
        except Exception as exc:
            raise ValueError("seed.from_snapshot requires integer msg_seq_cutoff") from exc
    if msg_seq_cutoff <= 0:
        raise ValueError("seed.from_snapshot.msg_seq_cutoff must be > 0")
    if tenant_key == src_tenant:
        raise ValueError("seed.from_snapshot destination tenant must differ from source tenant")

    from script.clone_tenant_snapshot import clone_to_tenant

    logger.info(
        "runner seed.from_snapshot: src={}/{} cutoff={} dst={}/{}",
        src_tenant,
        src_session,
        msg_seq_cutoff,
        tenant_key,
        session_key,
    )
    await clone_to_tenant(
        container.db,
        src_tenant=src_tenant,
        src_session=src_session,
        dst_tenant=tenant_key,
        dst_session=session_key,
        msg_seq_cutoff=msg_seq_cutoff,
        snapshot_at=snapshot_at or None,
        profile_limit=int(spec.get("profile_limit") or 3),
        diary_limit=int(spec.get("diary_limit") or 2),
        image_limit=int(spec.get("image_limit") or 3),
        force=_seed_bool(spec.get("force", False)),
    )


async def _resolve_snapshot_cutoff(
    db,
    *,
    src_tenant: str,
    src_session: str,
    snapshot_at: str,
    inclusive: bool = False,
) -> int:
    op = "<=" if inclusive else "<"
    async with db.acquire() as conn:
        row = await conn.fetchrow(
            f"""
            SELECT seq
              FROM agent.agent_messages
             WHERE user_id = $1
               AND session_id = $2
               AND created_at {op} $3
               AND deleted = false
             ORDER BY seq DESC
             LIMIT 1
            """,
            src_tenant,
            src_session,
            snapshot_at,
        )
    if not row:
        raise ValueError(
            "seed.from_snapshot cannot resolve msg_seq_cutoff before "
            f"{snapshot_at} for {src_tenant}/{src_session}"
        )
    return int(row["seq"])


def _normalize_snapshot_at(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    normalized = raw.replace("T", " ").replace("/", "-").strip()
    if "." in normalized:
        normalized = normalized.split(".", 1)[0]
    candidates = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ]
    for fmt in candidates:
        try:
            return datetime.strptime(normalized, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass
    return normalized


def _normalize_source_session_key(value: str) -> str:
    session = str(value or "").strip()
    if session and ":" not in session:
        return f"main:{session}"
    return session


def _first_seed_value(spec: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = spec.get(key)
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        return value
    return None


def _first_seed_text(spec: dict[str, Any], *keys: str) -> str:
    value = _first_seed_value(spec, *keys)
    return str(value or "").strip()


def _seed_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}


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
    existing_job = await container.image_repo.find_latest_job(tenant_key)
    if not existing_job:
        await container.image_repo.create_job(
            tenant_key=tenant_key,
            session_key=session_key,
            image_ref=image_url,
            message_id=str(spec.get("message_id") or "") or None,
            focus="image_full",
            status=str(spec.get("image_status") or "succeeded"),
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


async def _seed_memory_ledger(container, *, tenant_key: str, session_key: str, spec: Any) -> None:
    """Seed 一条 applied/pending 的 memory ledger，让 run_dream_now 不依赖对话压缩
    就有可调度的对象（dream 触发是基于 ledger，不是基于 memory 条目）。"""
    from simpleclaw.memory.ledger import MemoryLedgerRecord

    spec = spec if isinstance(spec, dict) else {}
    await container.memory_ledger_repo.create_ledger(
        MemoryLedgerRecord(
            tenant_key=tenant_key,
            session_key=session_key,
            source=str(spec.get("source") or "main"),
            status=str(spec.get("status") or "applied"),
            dream_status=str(spec.get("dream_status") or "pending"),
            trigger_type="context_compression",
        )
    )


async def _seed_skin_diary_result(container, *, tenant_key: str, spec: Any) -> None:
    del container, tenant_key, spec
    raise ValueError(
        "seed.skin_diary_result is disabled; SkinDiary results are owned by the external SkinDiary service."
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
    del container, tenant_key, session_key, spec
    raise ValueError(
        "seed.deep_report is disabled; DeepResearch content is owned by the external DeepResearch service."
    )


async def _seed_skincare_cabinet_product(container, *, tenant_key: str, spec: Any) -> None:
    spec = spec if isinstance(spec, dict) else {}
    brand = str(spec.get("brand") or "").strip()
    product_name = str(spec.get("product_name") or spec.get("productName") or "").strip()
    if not brand or not product_name:
        raise ValueError("seed.skincare_cabinet_products requires brand and product_name")
    product_id = await container.skincare_cabinet_repo.save_researched_product(
        user_id=tenant_key,
        brand=brand,
        product_name=product_name,
        usage_status=str(spec.get("usage_status") or "using").strip() or "using",
        image_url=str(spec.get("image_url") or spec.get("user_photo") or "").strip(),
        category=str(spec.get("category") or "面霜").strip(),
        core_efficacy=spec.get("core_efficacy") or ["保湿", "修护"],
        core_ingredients=spec.get("core_ingredients") or ["烟酰胺"],
        risk_ingredients=spec.get("risk_ingredients") or [],
        commercial_image=str(spec.get("commercial_image") or spec.get("image_url") or "").strip(),
        expiration_date=str(spec.get("expiration_date") or "").strip() or None,
        storage_conditions=str(spec.get("storage_conditions") or "常温避光保存").strip(),
        specifications=str(spec.get("specifications") or "30ml").strip(),
        creator="scenario_seed",
    )
    if bool(spec.get("in_cabinet", True)):
        await container.skincare_cabinet_repo.mark_in_cabinet(
            product_id=product_id,
            user_id=tenant_key,
            usage_status=str(spec.get("usage_status") or "using").strip() or "using",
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
    default_prompt_surface: str = "app",
    default_device_id: Any = None,
    default_device_code: Any = None,
    snapshot_observer: ScenarioSnapshotObserver,
) -> dict[str, Any]:
    if turn.get("scenario_action"):
        return await _run_scenario_action_turn(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            turn=turn,
            index=index,
            default_wait_s=default_wait_s,
            snapshot_observer=snapshot_observer,
        )
    if turn.get("tool"):
        return await _run_tool_turn(
            container,
            agent=agent,
            tenant_key=tenant_key,
            session_key=session_key,
            turn=turn,
            index=index,
            default_wait_s=default_wait_s,
            snapshot_observer=snapshot_observer,
        )
    if agent == "main":
        result = await _run_main_turn(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            turn=turn,
            index=index,
            default_wait_s=default_wait_s,
            default_prompt_surface=default_prompt_surface,
            default_device_id=default_device_id,
            default_device_code=default_device_code,
            snapshot_observer=snapshot_observer,
        )
    else:
        result = await _run_subagent_turn(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            turn=turn,
            index=index,
            default_wait_s=default_wait_s,
            snapshot_observer=snapshot_observer,
        )
    return result


async def _run_scenario_action_turn(
    container,
    *,
    tenant_key: str,
    session_key: str,
    turn: dict[str, Any],
    index: int,
    default_wait_s: float,
    snapshot_observer: ScenarioSnapshotObserver,
) -> dict[str, Any]:
    spec = turn.get("scenario_action") or {}
    action = str(spec.get("name") if isinstance(spec, dict) else spec).strip()
    phase = turn.get("phase") or "setup"
    measure = bool(turn.get("measure", False))
    before = await _snapshot(snapshot_observer, container, tenant_key, session_key)
    capture = TurnCapture()
    error: str | None = None
    reply = ""
    extra_result: dict[str, Any] = {}

    try:
        action_result = await _apply_scenario_action(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            action=action,
            spec=spec if isinstance(spec, dict) else {},
        )
        if isinstance(action_result, dict):
            reply = str(action_result.get("reply") or f"scenario action applied: {action}")
            extra_result = dict(action_result)
        else:
            reply = str(action_result or f"scenario action applied: {action}")
    except Exception as exc:
        error = str(exc)
    finally:
        capture.mark_first_token()
        capture.mark_done()

    wait_s = float(turn.get("wait_side_effects_s", default_wait_s) or 0)
    if wait_s > 0:
        await asyncio.sleep(wait_s)
    after = await _snapshot(snapshot_observer, container, tenant_key, session_key)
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
        snapshot_observer=snapshot_observer,
    )

    return _build_turn_result(
        index=index,
        message=str(turn.get("user") or f"[scenario_action] {action}"),
        phase=phase,
        measure=measure,
        reply=reply,
        error=error,
        capture=capture,
        before=before,
        after=after,
        extra=extra_result,
    )


def _dream_force_allowed(tenant_key: str, *, bypass_cooldown: bool) -> bool:
    """仅 test_* tenant 且显式 bypass 时，允许 force admission 跳过冷却。"""
    return bool(bypass_cooldown) and str(tenant_key or "").startswith("test_")


async def _apply_scenario_action(
    container,
    *,
    tenant_key: str,
    session_key: str,
    action: str,
    spec: dict[str, Any],
) -> dict[str, Any] | str | None:
    if action == "start_session_event_listener":
        target_session_key = _resolve_action_session_key(
            spec.get("session_key"),
            tenant_key=tenant_key,
            default=session_key,
        )
        await _start_session_event_listener(
            container,
            tenant_key=tenant_key,
            session_key=target_session_key,
        )
        return {
            "reply": f"started session event listener for {target_session_key}",
            "session_events": [],
        }

    if action == "wait_for_session_events":
        timeout_s = float(spec.get("timeout_s") or 180)
        max_events = int(spec.get("max_events") or 32)
        expect_source = str(spec.get("source") or "").strip()
        expect_activation_kind = str(spec.get("activation_kind") or "").strip()
        target_session_key = _resolve_action_session_key(
            spec.get("session_key"),
            tenant_key=tenant_key,
            default=session_key,
        )
        use_existing_listener = bool(spec.get("use_existing_listener", True))
        if use_existing_listener and _get_session_event_listener(container, tenant_key=tenant_key, session_key=target_session_key):
            events = await _wait_for_buffered_session_events(
                container,
                tenant_key=tenant_key,
                session_key=target_session_key,
                timeout_s=timeout_s,
                max_events=max_events,
                expect_source=expect_source,
                expect_activation_kind=expect_activation_kind,
            )
        else:
            events = await _wait_for_session_events(
                container,
                tenant_key=tenant_key,
                session_key=target_session_key,
                timeout_s=timeout_s,
                max_events=max_events,
                expect_source=expect_source,
                expect_activation_kind=expect_activation_kind,
            )
        texts: list[str] = []
        for event in events:
            event_type = str(event.get("type") or "")
            if event_type == "chunk":
                text = str(((event.get("data") or {}).get("text")) or event.get("text") or "")
                if text:
                    texts.append(text)
        reply = "".join(texts).strip() or f"captured {len(events)} session events"
        return {
            "reply": reply,
            "session_events": events,
        }

    if action == "mark_latest_runtime_task":
        task_type = str(spec.get("task_type") or "").strip()
        status = str(spec.get("status") or "succeeded").strip()
        if not task_type:
            raise ValueError("scenario_action.mark_latest_runtime_task requires task_type")
        task = await container.runtime_task_repo.find_latest_task_for(
            tenant_key=tenant_key,
            task_type=task_type,
        )
        if not task:
            return
        task_id = str(task.get("task_id") or "")
        if status == "succeeded":
            await container.runtime_task_repo.mark_succeeded(
                task_id,
                summary=str(spec.get("summary") or "scenario action marked succeeded"),
            )
            return
        if status == "failed":
            await container.runtime_task_repo.mark_failed(
                task_id,
                error=str(spec.get("error") or "scenario action marked failed"),
            )
            return
        if status == "wait_external":
            await container.runtime_task_repo.mark_wait_external(
                task_id,
                external_job_id=str(task.get("external_job_id") or ""),
                summary=str(spec.get("summary") or "scenario action marked wait_external"),
            )
            return
        raise ValueError(f"unsupported runtime task status for scenario action: {status}")

    if action == "age_latest_image_job":
        days = int(spec.get("days") or 1)
        if days <= 0:
            raise ValueError("scenario_action.age_latest_image_job days must be positive")
        await _age_latest_image_job(container, tenant_key=tenant_key, days=days)
        return

    if action == "run_dream_now":
        return await _run_dream_now(
            container,
            tenant_key=tenant_key,
            bypass_cooldown=bool(spec.get("bypass_cooldown", True)),
            timeout_s=float(spec.get("timeout_s") or 60),
        )

    if action in {"wait_for_side_effects", "wait", "noop"}:
        return

    if action == "advance_runtime_time":
        seconds = _scenario_time_delta_seconds(spec)
        if seconds <= 0:
            raise ValueError("scenario_action.advance_runtime_time requires a positive time delta")
        result = await _advance_runtime_time(container, tenant_key=tenant_key, seconds=seconds)
        hours = seconds / 3600
        return {
            "reply": f"advanced runtime time by {hours:g}h",
            **result,
        }

    if action == "complete_latest_cabinet_research":
        task = await container.runtime_task_repo.find_latest_task_for(
            tenant_key=tenant_key,
            task_type="cabinet_product_research",
        )
        if not task:
            return

        payload = dict(task.get("payload") or {})
        brand = str(spec.get("brand") or payload.get("brand") or payload.get("productName") or "").strip()
        product_name = str(spec.get("product_name") or payload.get("productName") or "").strip()
        usage_status = str(spec.get("usage_status") or payload.get("usage_status") or "using").strip() or "using"
        image_url = str(spec.get("image_url") or payload.get("imageUrl") or "").strip()
        if not brand or not product_name:
            raise ValueError("scenario_action.complete_latest_cabinet_research requires brand and product_name")

        product_id = await container.skincare_cabinet_repo.save_researched_product(
            user_id=tenant_key,
            brand=brand,
            product_name=product_name,
            usage_status=usage_status,
            image_url=image_url,
            category=str(spec.get("category") or "精华/面霜").strip(),
            core_efficacy=spec.get("core_efficacy") or ["提亮", "修护"],
            core_ingredients=spec.get("core_ingredients") or ["烟酰胺", "光甘草定"],
            risk_ingredients=spec.get("risk_ingredients") or [],
            commercial_image=str(spec.get("commercial_image") or image_url).strip(),
            expiration_date=str(spec.get("expiration_date") or "").strip() or None,
            storage_conditions=str(spec.get("storage_conditions") or "常温避光保存").strip(),
            specifications=str(spec.get("specifications") or "30ml").strip(),
            creator="scenario_action.complete_latest_cabinet_research",
        )
        await container.runtime_task_repo.mark_succeeded(
            str(task.get("task_id") or ""),
            summary=str(spec.get("summary") or "scenario action completed cabinet product research"),
            business_ref_type="skincare_cabinet_product",
            business_ref_id=str(product_id),
            output_json={
                "product_id": product_id,
                "brand": brand,
                "product_name": product_name,
                "in_cabinet": 0,
                "usage_status": usage_status,
                "source": "scenario_action.complete_latest_cabinet_research",
            },
        )
        await dispatch_obligations_for_dependency(
            obligation_repo=container.obligation_repo,
            runtime=container.runtime,
            tenant_key=tenant_key,
            dependency_type=DEPENDENCY_CABINET_PRODUCT_RESEARCH_SUCCEEDED,
            source_session_key=str(task.get("session_key") or session_key or ""),
            source_task_id=str(task.get("task_id") or ""),
            dependency_business_ref_type="skincare_cabinet_product",
            dependency_business_ref_id=str(product_id),
            document_repo=container.doc_repo,
        )
        return

    if action == "set_user_md":
        content = str(spec.get("content") or "").strip()
        if not content:
            raise ValueError("scenario_action.set_user_md requires non-empty content")
        await container.doc_repo.set(tenant_key, "USER.md", content)
        return

    if action == "mock_latest_image_analysis_profile_ready":
        task = await container.runtime_task_repo.find_latest_task_for(
            tenant_key=tenant_key,
            task_type="image_analysis",
        )
        payload = dict((task or {}).get("payload") or {})
        image_ref = str(spec.get("image_url") or payload.get("image") or payload.get("image_ref") or "").strip()
        image_id = str(spec.get("analysis_id") or payload.get("image_id") or "").strip()
        message_id = str(spec.get("message_id") or payload.get("message_id") or "").strip()
        latest_job = await container.image_repo.find_latest_job(tenant_key)
        if not image_ref:
            image_ref = str((latest_job or {}).get("image_ref") or "").strip()
        if not image_id:
            image_id = str((latest_job or {}).get("image_id") or "").strip()
        if not message_id:
            message_id = str((latest_job or {}).get("message_id") or "").strip()
        if not image_ref:
            image_ref = "https://example.test/seed-face.jpg"

        job = await container.image_repo.create_job(
            tenant_key=tenant_key,
            session_key=session_key,
            image_ref=image_ref,
            message_id=message_id or None,
            focus="image_full",
            status="uploaded",
        )
        envelope = build_image_analysis_envelope(
            tenant_key=tenant_key,
            session_key=session_key,
            origin_session_key=session_key,
            image_ref=image_ref,
            job_id=str(job.get("job_id") or ""),
            image_id=str(image_id or job.get("image_id") or ""),
            message_id=message_id or str(job.get("message_id") or ""),
            query=str(spec.get("query") or payload.get("query") or ""),
            source="scenario_mock",
        )
        queue_id = str(spec.get("queue_id") or "scenario-mock-image-analysis")
        await container.runtime_task_repo.record_queued(
            envelope,
            queue_message_id=queue_id,
            tool_name="analyze_image",
            summary=str(spec.get("queued_summary") or "scenario action queued mocked image analysis"),
        )
        await container.image_repo.mark_queued(
            str(job.get("job_id") or ""),
            task_id=envelope.task_id,
            queue_id=queue_id,
            payload=envelope.payload,
        )
        await container.runtime_task_repo.mark_wait_external(
            envelope.task_id,
            external_job_id=str(spec.get("external_job_id") or "mock-image-analysis"),
            summary=str(spec.get("summary") or "scenario action mocked image analysis wait_external"),
        )
        await container.image_repo.mark_wait_external(
            str(job.get("job_id") or ""),
            external_job_id=str(spec.get("external_job_id") or "mock-image-analysis"),
            response={"source": "scenario_action.mock_latest_image_analysis_profile_ready"},
        )
        await _seed_skin_profile(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            spec={
                "image_url": image_ref or "https://example.test/seed-face.jpg",
                "analysis_id": image_id or str(job.get("image_id") or "") or hashlib.sha256((image_ref or tenant_key).encode("utf-8")).hexdigest(),
                "message_id": message_id or str(job.get("message_id") or ""),
                "sync_status": str(spec.get("sync_status") or "pending"),
                "sync_reason": str(spec.get("sync_reason") or ""),
                "skin_attribute": spec.get("skin_attribute"),
                "signals": spec.get("signals"),
                "advantages": spec.get("advantages"),
                "overall_state": str(spec.get("overall_state") or "整体稳定，重点关注黑眼圈与痘印。"),
            },
        )
        return

    raise ValueError(f"unsupported scenario_action: {action}")


async def _run_dream_now(
    container,
    *,
    tenant_key: str,
    bypass_cooldown: bool,
    timeout_s: float,
) -> dict[str, Any]:
    """场景内同步触发 dream：claim applied ledger，调度 job，再轮询 job 到完成。"""
    force = _dream_force_allowed(tenant_key, bypass_cooldown=bypass_cooldown)
    if bypass_cooldown and not force:
        logger.warning("run_dream_now: bypass_cooldown ignored for non-test tenant {}", tenant_key)

    # dream 前 skin 条目数（用于"合并前后条目数"对比，看 severity 有没有收敛）
    skin_before = sum(1 for e in await _memory_entries(container, tenant_key) if e.get("is_skin"))

    ledgers = await container.memory_ledger_repo.list_dream_pending(
        tenant_key=tenant_key, limit=10
    )
    job_ids: list[str] = []
    for ledger in ledgers:
        if ledger.status != "applied":
            continue
        signal = memory_ledger_applied_signal(ledger)
        candidate = DreamCandidate.from_signal(signal, trigger="memory_threshold")
        claimed = await container.memory_ledger_repo.claim_pending_for_dream(
            ledger_ids=[ledger.ledger_id],
            candidate_id=candidate.candidate_id,
            metadata={
                "dream_candidate_id": candidate.candidate_id,
                "dream_signal_type": "memory_ledger_applied",
                "dream_manual_run": True,
            },
        )
        if not claimed:
            continue
        ctx = DreamAdmissionContext(force=True) if force else None
        try:
            result = await container.dream_scheduler.schedule(candidate, context=ctx)
        except Exception as exc:
            await container.memory_ledger_repo.update_ledger(
                ledger.ledger_id,
                dream_status="pending",
                metadata={
                    "dream_schedule_error": str(exc) or exc.__class__.__name__,
                    "dream_last_candidate_id": candidate.candidate_id,
                    "dream_manual_run": True,
                },
            )
            continue
        if result.admitted and result.job is not None:
            job_ids.append(result.job.job_id)
            await container.memory_ledger_repo.update_ledger(
                ledger.ledger_id,
                dream_status="scheduled",
                metadata={
                    "dream_job_id": result.job.job_id,
                    "dream_queue_message_id": result.queue_message_id,
                    "dream_manual_run": True,
                },
            )
        else:
            await container.memory_ledger_repo.update_ledger(
                ledger.ledger_id,
                dream_status="pending",
                metadata={
                    "dream_defer_reason": result.decision.reason,
                    "dream_last_candidate_id": candidate.candidate_id,
                    "dream_manual_run": True,
                },
            )

    # 轮询 job 到 completed / failed / 超时
    deadline = time.monotonic() + timeout_s
    final_status: dict[str, str] = {}
    pending = set(job_ids)
    while pending and time.monotonic() < deadline:
        await asyncio.sleep(0.5)
        for job_id in list(pending):
            job = await container.dream_repo.get_job(job_id)
            status = str(getattr(job, "status", "") or "")
            if status in {"completed", "failed", "skipped"}:
                final_status[job_id] = status
                pending.discard(job_id)

    for job_id in pending:
        final_status[job_id] = "timeout"

    # dream 后 skin 条目数；合并成功应当减少（多条冗余 → 收敛为更少的趋势条目）
    skin_after = sum(1 for e in await _memory_entries(container, tenant_key) if e.get("is_skin"))

    return {
        "reply": (
            f"run_dream_now scheduled={len(job_ids)} statuses={final_status} "
            f"skin_before={skin_before} skin_after={skin_after} delta={skin_after - skin_before}"
        ),
        "dream_job_ids": job_ids,
        "dream_status": final_status,
        "skin_before": skin_before,
        "skin_after": skin_after,
        "skin_merge_delta": skin_after - skin_before,
    }


def _resolve_action_session_key(raw: Any, *, tenant_key: str, default: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return default
    return text.replace("{tenant_key}", tenant_key)


async def _start_scenario_session_listeners(
    container,
    *,
    tenant_key: str,
    default_session_key: str,
    scenario: dict[str, Any],
) -> None:
    session_cfg = scenario.get("session") or {}
    subscriptions = session_cfg.get("subscriptions") or []
    if isinstance(subscriptions, (str, dict)):
        subscriptions = [subscriptions]

    for item in subscriptions:
        if isinstance(item, dict):
            raw_session_key = item.get("session_key") or item.get("session")
        else:
            raw_session_key = item
        target_session_key = _resolve_action_session_key(
            raw_session_key,
            tenant_key=tenant_key,
            default=default_session_key,
        )
        await _start_session_event_listener(
            container,
            tenant_key=tenant_key,
            session_key=target_session_key,
        )


def _event_listener_key(*, tenant_key: str, session_key: str) -> str:
    return f"{tenant_key}:{session_key}"


def _listener_registry(container) -> dict[str, dict[str, Any]]:
    registry = getattr(container, "_scenario_event_listeners", None)
    if registry is None:
        registry = {}
        setattr(container, "_scenario_event_listeners", registry)
    return registry


def _get_session_event_listener(container, *, tenant_key: str, session_key: str) -> dict[str, Any] | None:
    return _listener_registry(container).get(_event_listener_key(tenant_key=tenant_key, session_key=session_key))


async def _start_session_event_listener(
    container,
    *,
    tenant_key: str,
    session_key: str,
) -> None:
    registry = _listener_registry(container)
    key = _event_listener_key(tenant_key=tenant_key, session_key=session_key)
    existing = registry.get(key)
    if existing is not None:
        return

    baseline_events = await _observe_session_completion_events(
        container,
        tenant_key=tenant_key,
        session_key=session_key,
    )
    state: dict[str, Any] = {
        "tenant_key": tenant_key,
        "session_key": session_key,
        "events": [],
        "baseline_event_ids": {
            str(item.get("event_id") or "")
            for item in baseline_events or []
            if str(item.get("event_id") or "")
            and str(item.get("status") or "") in {"activated", "provider_consumed"}
        },
        "baseline_ready": baseline_events is not None,
        "buffered_event_ids": set(),
        "delivered_event_ids": set(),
        "closed": False,
    }
    registry[key] = state


async def _wait_for_buffered_session_events(
    container,
    *,
    tenant_key: str,
    session_key: str,
    timeout_s: float,
    max_events: int,
    expect_source: str,
    expect_activation_kind: str,
) -> list[dict[str, Any]]:
    state = _get_session_event_listener(container, tenant_key=tenant_key, session_key=session_key)
    if state is None:
        return await _wait_for_session_events(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            timeout_s=timeout_s,
            max_events=max_events,
            expect_source=expect_source,
            expect_activation_kind=expect_activation_kind,
        )

    started_at = time.monotonic()
    cursor = 0
    events: list[dict[str, Any]] = []

    while len(events) < max_events:
        await _refresh_session_event_listener(container, state)
        buffered = state.get("events") or []
        while cursor < len(buffered) and len(events) < max_events:
            event = buffered[cursor]
            cursor += 1
            if not isinstance(event, dict):
                continue
            if expect_source:
                data = event.get("data") or {}
                source = str(data.get("source") or event.get("source") or "")
                if source != expect_source:
                    continue
            if expect_activation_kind:
                data = event.get("data") or {}
                kind = str(data.get("activation_kind") or event.get("activation_kind") or "")
                if kind != expect_activation_kind:
                    continue
            event_id = str((event.get("data") or {}).get("event_id") or event.get("event_id") or "")
            if event_id and event_id in state["delivered_event_ids"]:
                continue
            if event_id:
                state["delivered_event_ids"].add(event_id)
            events.append(event)
        if events:
            return events

        remaining = timeout_s - (time.monotonic() - started_at)
        if remaining <= 0 or state.get("closed"):
            break
        await asyncio.sleep(min(0.5, remaining))

    return events


async def _wait_for_session_events(
    container,
    *,
    tenant_key: str,
    session_key: str,
    timeout_s: float,
    max_events: int,
    expect_source: str,
    expect_activation_kind: str,
) -> list[dict[str, Any]]:
    await _start_session_event_listener(
        container,
        tenant_key=tenant_key,
        session_key=session_key,
    )
    return await _wait_for_buffered_session_events(
        container,
        tenant_key=tenant_key,
        session_key=session_key,
        timeout_s=timeout_s,
        max_events=max_events,
        expect_source=expect_source,
        expect_activation_kind=expect_activation_kind,
    )


async def _refresh_session_event_listener(container, state: dict[str, Any]) -> None:
    rows = await _observe_session_completion_events(
        container,
        tenant_key=str(state.get("tenant_key") or ""),
        session_key=str(state.get("session_key") or ""),
    )
    if rows is None:
        return
    baseline_ids = state["baseline_event_ids"]
    if not state.get("baseline_ready"):
        baseline_ids.update(
            str(row.get("event_id") or "")
            for row in rows
            if str(row.get("event_id") or "")
            and str(row.get("status") or "") in {"activated", "provider_consumed"}
        )
        state["baseline_ready"] = True
        return
    buffered_ids = state["buffered_event_ids"]
    for row in rows:
        event_id = str(row.get("event_id") or "")
        if not event_id or event_id in baseline_ids or event_id in buffered_ids:
            continue
        status = str(row.get("status") or "").strip()
        consumed_by = str(row.get("consumed_by") or "").strip()
        if status not in {"activated", "provider_consumed"}:
            continue
        source = "provider" if status == "provider_consumed" or consumed_by == "provider" else "system_activation"
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        state["events"].append({
            "type": "activation",
            "data": {
                "event_id": event_id,
                "source": source,
                "activation_kind": str(row.get("activation_kind") or ""),
                "status": status,
                "consumed_by": consumed_by,
                "task_id": str(row.get("task_id") or ""),
                "summary": str(row.get("summary") or ""),
                "text": str(row.get("reminder_text") or ""),
                "payload": payload,
            },
        })
        buffered_ids.add(event_id)


async def _observe_session_completion_events(
    container,
    *,
    tenant_key: str,
    session_key: str,
) -> list[dict[str, Any]] | None:
    timeout_s = max(
        0.1,
        float(os.getenv("SCENARIO_EVENT_QUERY_TIMEOUT_S", "2")),
    )
    try:
        return await asyncio.wait_for(
            _read_session_completion_events(
                container,
                tenant_key=tenant_key,
                session_key=session_key,
            ),
            timeout=timeout_s,
        )
    except Exception as exc:
        logger.warning(
            "scenario.session_event_observation.degraded tenant={} session={} type={} err={}",
            tenant_key,
            session_key,
            type(exc).__name__,
            exc,
        )
        return None


async def _read_session_completion_events(
    container,
    *,
    tenant_key: str,
    session_key: str,
) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT event_id, task_id, activation_kind, status, consumed_by,
                   summary, reminder_text, payload_json, created_at, updated_at
              FROM (
                    SELECT event_id, task_id, activation_kind, status, consumed_by,
                           summary, reminder_text, payload_json, created_at, updated_at
                      FROM agent.agent_completion_events
                     WHERE user_id = $1
                       AND session_id = $2
                       AND deleted = false
                     ORDER BY updated_at DESC, created_at DESC
                     LIMIT 200
                   ) recent
             ORDER BY updated_at ASC, created_at ASC
            """,
            tenant_key,
            session_key,
        )
    return [
        {
            "event_id": str(row["event_id"] or ""),
            "task_id": str(row["task_id"] or ""),
            "activation_kind": str(row["activation_kind"] or ""),
            "status": str(row["status"] or ""),
            "consumed_by": str(row["consumed_by"] or ""),
            "summary": str(row["summary"] or ""),
            "reminder_text": str(row["reminder_text"] or ""),
            "payload": _json_dict(row["payload_json"]),
        }
        for row in rows
    ]


async def _age_latest_image_job(container, *, tenant_key: str, days: int) -> None:
    async with container.db.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT media_id, created_at, updated_at, started_at, completed_at
              FROM agent.agent_media_assets
             WHERE user_id = $1
               AND media_type = 'image'
               AND latest_analysis_status = 'succeeded'
               AND deleted = false
             ORDER BY created_at DESC
             LIMIT 1
            """,
            tenant_key,
        )
    if row is None:
        return
    job_id = str(row["media_id"] or "")
    shifted = {
        "created_at": _shift_pg_time(row["created_at"], days=days),
        "updated_at": _shift_pg_time(row["updated_at"], days=days),
        "started_at": _shift_pg_time(row["started_at"], days=days),
        "completed_at": _shift_pg_time(row["completed_at"], days=days),
    }
    async with container.db.acquire() as conn:
        await conn.execute(
            """
            UPDATE agent.agent_media_assets
               SET created_at = $1,
                   updated_at = $2,
                   started_at = $3,
                   completed_at = $4
             WHERE user_id = $5
               AND media_id = $6
               AND deleted = false
            """,
            shifted["created_at"],
            shifted["updated_at"],
            shifted["started_at"],
            shifted["completed_at"],
            tenant_key,
            job_id,
        )


def _scenario_time_delta_seconds(spec: dict[str, Any]) -> int:
    seconds = int(spec.get("seconds") or 0)
    seconds += int(float(spec.get("minutes") or 0) * 60)
    seconds += int(float(spec.get("hours") or 0) * 3600)
    seconds += int(float(spec.get("days") or 0) * 86400)
    return seconds


async def _advance_runtime_time(container, *, tenant_key: str, seconds: int) -> dict[str, Any]:
    """Age tenant-scoped records so later turns observe elapsed time without sleeping."""
    table_specs: list[tuple[str, str, tuple[str, ...]]] = [
        ("agent.agent_sessions", "user_id", ("created_at", "updated_at")),
        ("agent.agent_messages", "user_id", ("created_at", "updated_at")),
        ("agent.agent_media_assets", "user_id", ("created_at", "updated_at", "started_at", "completed_at")),
        ("agent.agent_runtime_tasks", "user_id", ("created_at", "updated_at", "completed_at")),
        ("agent.agent_completion_events", "user_id", ("created_at", "updated_at", "consumed_at")),
        ("agent.agent_tool_invocations", "user_id", ("created_at", "updated_at", "completed_at")),
        ("agent.agent_obligations", "user_id", ("created_at", "updated_at")),
        ("agent.agent_documents", "user_id", ("created_at", "updated_at")),
        ("agent.agent_document_versions", "user_id", ("created_at",)),
        ("agent.agent_document_block_meta", "user_id", ("last_synced_at", "created_at", "updated_at")),
        ("agent.agent_memory_entries", "user_id", ("last_referenced_at", "created_at", "updated_at")),
        ("agent.agent_memory_ledgers", "user_id", ("created_at", "updated_at")),
        ("agent.agent_cron_jobs", "user_id", ("created_at", "updated_at", "next_run_at", "last_run_at")),
        ("agent.agent_action_usage", "user_id", ("created_at", "updated_at")),
        ("agent.agent_subagent_runs", "user_id", ("created_at", "updated_at", "completed_at")),
        ("agent.agent_subagent_artifacts", "user_id", ("created_at", "updated_at")),
    ]
    updated: dict[str, int] = {}
    async with container.db.acquire() as conn:
        for table, tenant_column, columns in table_specs:
            existing_columns = await _pg_existing_columns(conn, table)
            if not existing_columns:
                updated[table] = 0
                continue
            if tenant_column not in existing_columns:
                updated[table] = 0
                continue
            active_columns = [column for column in columns if column in existing_columns]
            if not active_columns:
                updated[table] = 0
                continue
            assignments = ", ".join(
                f"{column} = CASE WHEN {column} IS NULL THEN NULL ELSE {column} - ($1 * interval '1 second') END"
                for column in active_columns
            )
            deleted_filter = " AND deleted = false" if "deleted" in existing_columns else ""
            result = await conn.execute(
                f"""
                UPDATE {table}
                   SET {assignments}
                 WHERE {tenant_column} = $2
                   {deleted_filter}
                """,
                seconds,
                tenant_key,
            )
            updated[table] = _pg_command_rowcount(result)
    return {
        "advanced_seconds": seconds,
        "advanced_tables": updated,
    }


def _shift_pg_time(value: Any, *, days: int) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value - timedelta(days=days)
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt) - timedelta(days=days)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text) - timedelta(days=days)
    except ValueError:
        return None


def _pg_command_rowcount(result: Any) -> int:
    parts = str(result or "").strip().split()
    if not parts:
        return 0
    try:
        return int(parts[-1])
    except ValueError:
        return 0


async def _pg_existing_columns(conn: Any, relation: str) -> set[str]:
    schema, table = _split_pg_relation(relation)
    row = await conn.fetchrow("SELECT to_regclass($1) AS oid", relation)
    if not row or row["oid"] is None:
        return set()
    rows = await conn.fetch(
        """
        SELECT column_name
          FROM information_schema.columns
         WHERE table_schema = $1
           AND table_name = $2
        """,
        schema,
        table,
    )
    return {str(item["column_name"]) for item in rows}


def _split_pg_relation(relation: str) -> tuple[str, str]:
    parts = str(relation or "").split(".", 1)
    if len(parts) == 2:
        return parts[0], parts[1]
    return "public", parts[0]


async def _run_tool_turn(
    container,
    *,
    agent: str,
    tenant_key: str,
    session_key: str,
    turn: dict[str, Any],
    index: int,
    default_wait_s: float,
    snapshot_observer: ScenarioSnapshotObserver,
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
    before = await _snapshot(snapshot_observer, container, tenant_key, session_key)

    if media:
        await _record_uploaded_images(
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
    restore = wrap_tool_registry(registry, capture)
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
    after = await _snapshot(snapshot_observer, container, tenant_key, session_key)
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
        snapshot_observer=snapshot_observer,
    )

    return _build_turn_result(
        index=index,
        message=message,
        media=media,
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
    default_prompt_surface: str = "app",
    default_device_id: Any = None,
    default_device_code: Any = None,
    snapshot_observer: ScenarioSnapshotObserver,
) -> dict[str, Any]:
    turn_started_ms = int(time.time() * 1000)
    message = str(turn.get("user") or "")
    media = list(turn.get("media") or [])
    prompt_surface = str(turn.get("prompt_surface") or default_prompt_surface or "app").strip().lower() or "app"
    device_id = turn.get("device_id") or turn.get("deviceId") or default_device_id
    device_code = turn.get("device_code") or turn.get("deviceCode") or default_device_code
    phase = turn.get("phase") or "measured"
    measure = bool(turn.get("measure", phase == "measured"))
    logger.info(
        "scenario.turn.start idx={} tenant={} session={} msg_len={} media_n={}",
        index, tenant_key, session_key, len(message), len(media),
    )
    before = await _snapshot(snapshot_observer, container, tenant_key, session_key)
    logger.info("scenario.turn.snapshot_before.done idx={}", index)

    if media:
        await _record_uploaded_images(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            media=media,
            message_id=None,
            query=message,
        )
        logger.info("scenario.turn.media_recorded idx={}", index)

    capabilities = capabilities_from_device_context(
        device_id=device_id,
        device_code=device_code,
        prompt_surface=prompt_surface,
    )
    loop = await container.sessions.get_or_create(
        session_key,
        tenant_key,
        capabilities=capabilities,
    )
    await container.sessions.maybe_compress(session_key, tenant_key)
    logger.info("scenario.turn.session_ready idx={} history_n={}", index, len(loop.messages))

    capture = TurnCapture()
    restore = wrap_all_tool_registries(capture)
    prompt_captures: list[dict[str, Any]] = []
    attention_captures: list[dict[str, Any]] = []
    prompt_capture_chars = int(turn.get("capture_prompt_chars") or (50000 if index == 1 else 12000))
    main_reply_parts: list[str] = []
    first_token_parts: list[str] = []
    error: str | None = None
    first_token_status = ""
    first_token_detail = ""
    first_token_prompt_capture: dict[str, Any] | None = None
    opener_input = build_first_token_user_message(message, media)
    if getattr(container, "first_token_agent", None) is not None and opener_input.strip():
        logger.info("scenario.turn.first_token_prompt_capture.start idx={}", index)
        first_token_prompt_capture = await _capture_first_token_prompt(
            container.first_token_agent,
            tenant_key=tenant_key,
            session_key=session_key,
            user_message=opener_input,
            history=loop.messages,
            consolidated_from=loop.consolidated_from,
            history_offset=getattr(loop, "history_offset", None),
            prompt_surface=prompt_surface,
        )
        logger.info("scenario.turn.first_token_prompt_capture.done idx={}", index)

    capture_prompt = bool(turn.get("capture_prompt", True))

    def _on_prompt_messages(messages: list[dict[str, Any]]) -> None:
        if not capture_prompt:
            return
        prompt_captures.append(_summarize_prompt_messages(
            messages,
            call_no=len(prompt_captures) + 1,
            max_chars=max(200, prompt_capture_chars),
        ))

    def _on_attention_packets(packets: list[AttentionPacket]) -> None:
        if not capture_prompt:
            return
        attention_captures.append({
            "call": len(attention_captures) + 1,
            "packets": _summarize_attention_packets(packets),
        })

    def _encode_event(kind: str, **payload: Any) -> str:
        return json.dumps({"kind": kind, **payload}, ensure_ascii=False)

    def _on_main_text(token: str) -> str:
        return _encode_event("main_text", text=token)

    def _on_first_token_text(token: str) -> str:
        return _encode_event("first_token_text", text=token)

    def _on_first_token_status(status: str, **payload: Any) -> str:
        return _encode_event("first_token_status", status=status, **payload)

    def _on_done() -> str:
        return _encode_event("done")

    def _on_error(msg: str) -> str:
        return _encode_event("error", error=msg)

    queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=128)
    ingress = container.main_session_ingress
    if ingress is None:
        raise RuntimeError("main_session_ingress is not initialized")

    should_cancel_ingress = True
    try:
        logger.info("scenario.turn.ingress_submit.start idx={}", index)
        ingress_id = await ingress.submit_user_message(
            session_key=session_key,
            tenant_key=tenant_key,
            message=message,
            queue=queue,
            on_text=_on_main_text,
            on_done=_on_done,
            on_error=_on_error,
            on_first_token_text=_on_first_token_text,
            on_first_token_status=_on_first_token_status,
            media=media,
            message_id=None,
            device_id=device_id,
            device_code=device_code,
            prompt_surface=prompt_surface,
            origin_session_key=f"main:{tenant_key}",
            on_prompt_messages=_on_prompt_messages if capture_prompt else None,
            on_attention_packets=_on_attention_packets if capture_prompt else None,
        )
        logger.info("scenario.turn.ingress_submit.done idx={} ingress_id={}", index, ingress_id)
        while True:
            raw = await queue.get()
            if raw is None:
                break
            try:
                event = json.loads(raw)
            except Exception:
                continue
            kind = str(event.get("kind") or "")
            if kind == "first_token_text":
                capture.mark_first_token()
                first_token_parts.append(str(event.get("text") or ""))
            elif kind == "main_text":
                capture.mark_first_token()
                main_reply_parts.append(str(event.get("text") or ""))
            elif kind == "first_token_status":
                first_token_status = str(event.get("status") or "")
                if event.get("detail"):
                    first_token_detail = str(event.get("detail") or "")
            elif kind == "done":
                capture.mark_done()
                continue
            elif kind == "error":
                error = str(event.get("error") or "")
                capture.mark_done()
                break
        if error is None:
            should_cancel_ingress = False
    finally:
        if should_cancel_ingress and "ingress_id" in locals():
            await ingress.cancel(ingress_id)
        restore()

    first_token_reply = "".join(first_token_parts).strip()
    main_reply = "".join(main_reply_parts)
    reply = join_first_token_reply(first_token_reply, main_reply)
    wait_s = float(turn.get("wait_side_effects_s", default_wait_s) or 0)
    if wait_s > 0:
        await asyncio.sleep(wait_s)
    after = await _snapshot(snapshot_observer, container, tenant_key, session_key)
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
        snapshot_observer=snapshot_observer,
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
        "media": media,
        "prompt_surface": prompt_surface,
        "device_id": device_id,
        "device_code": device_code,
        "phase": phase,
        "measure": measure,
        "reply": reply,
        "first_token_reply": first_token_reply,
        "first_token_status": first_token_status,
        "first_token_detail": first_token_detail,
        "first_token_prompt_capture": first_token_prompt_capture,
        "main_reply": main_reply,
        "error": error,
        "ttft_ms": capture.ttft_ms,
        "total_ms": capture.total_ms,
        "tools_called": capture.tools_called,
        "tools": [item.__dict__ for item in capture.tools],
        "prompt_captures": prompt_captures,
        "attention_captures": attention_captures,
        "runtime_tasks_created": runtime_tasks_created,
        "image_jobs_created": image_jobs_created,
        "cron_jobs_created": cron_jobs_created,
        "docs_before": before["docs"],
        "docs_after": after["docs"],
        "doc_delta": doc_delta,
        "topic_state_before": before.get("topic_state"),
        "topic_state_after": after.get("topic_state"),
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
        "snapshot_errors": _snapshot_errors(before, after),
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
    extra: dict[str, Any] | None = None,
    media: list[str] | None = None,
) -> dict[str, Any]:
    result = {
        "turn": index,
        "user": message,
        "media": list(media or []),
        "phase": phase,
        "measure": measure,
        "reply": reply,
        "first_token_reply": "",
        "first_token_status": "",
        "first_token_detail": "",
        "main_reply": reply,
        "error": error,
        "ttft_ms": capture.ttft_ms,
        "total_ms": capture.total_ms,
        "tools_called": capture.tools_called,
        "tools": [item.__dict__ for item in capture.tools],
        "prompt_captures": [],
        "attention_captures": [],
        "runtime_tasks_created": _runtime_tasks_created(before, after),
        "image_jobs_created": _image_jobs_created(before, after),
        "cron_jobs_created": _cron_jobs_created(before, after),
        "docs_before": before["docs"],
        "docs_after": after["docs"],
        "doc_delta": _doc_delta(before, after),
        "topic_state_before": before.get("topic_state"),
        "topic_state_after": after.get("topic_state"),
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
        "snapshot_errors": _snapshot_errors(before, after),
    }
    result["memory_entries"] = (after or {}).get("memory_entries") or []
    result["memory_ledgers"] = (after or {}).get("memory_ledgers") or []
    result["dream_artifacts"] = (after or {}).get("dream_artifacts") or []
    result["dream_artifacts_created"] = _dream_artifacts_created(before, after)
    if extra:
        result.update(extra)
    return result


async def _run_subagent_turn(
    container,
    *,
    tenant_key: str,
    session_key: str,
    turn: dict[str, Any],
    index: int,
    default_wait_s: float,
    snapshot_observer: ScenarioSnapshotObserver,
) -> dict[str, Any]:
    message = str(turn.get("user") or "")
    media = list(turn.get("media") or [])
    phase = turn.get("phase") or "measured"
    measure = bool(turn.get("measure", phase == "measured"))
    before = await _snapshot(snapshot_observer, container, tenant_key, session_key)

    if media:
        await _record_uploaded_images(
            container,
            tenant_key=tenant_key,
            session_key=session_key,
            media=media,
            message_id=None,
            query=message,
        )

    capture = TurnCapture()
    restore = wrap_all_tool_registries(capture)
    prompt_captures: list[dict[str, Any]] = []
    attention_captures: list[dict[str, Any]] = []
    prompt_capture_chars = int(turn.get("capture_prompt_chars") or (50000 if index == 1 else 12000))
    reply_parts: list[str] = []
    first_token_parts: list[str] = []
    first_token_status = "disabled"
    first_token_detail = ""
    error: str | None = None

    async def _on_token(token: str) -> None:
        capture.mark_first_token()
        reply_parts.append(token)

    async def _on_first_token(token: str) -> None:
        capture.mark_first_token()
        first_token_parts.append(token)

    async def _on_first_token_status(status: str, **payload: Any) -> None:
        nonlocal first_token_status, first_token_detail
        first_token_status = status
        detail = payload.get("detail")
        if detail:
            first_token_detail = str(detail)

    def _on_prompt_messages(messages: list[dict]) -> None:
        prompt_captures.append(_summarize_prompt_messages(
            messages,
            call_no=len(prompt_captures) + 1,
            max_chars=max(200, prompt_capture_chars),
        ))

    def _on_attention_packets(packets: list[AttentionPacket]) -> None:
        attention_captures.append({
            "call": len(attention_captures) + 1,
            "packets": _summarize_attention_packets(packets),
        })

    try:
        reply = await container.subagent_store.run_turn(
            session_key=session_key,
            tenant_key=tenant_key,
            message=message,
            on_token=_on_token,
            media=media,
            message_id=None,
            origin_session_key=f"main:{tenant_key}",
            first_token_agent=getattr(container, "first_token_agent", None),
            on_first_token=_on_first_token,
            on_first_token_status=_on_first_token_status,
            on_prompt_messages=_on_prompt_messages if bool(turn.get("capture_prompt", True)) else None,
            on_attention_packets=_on_attention_packets if bool(turn.get("capture_prompt", True)) else None,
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
    after = await _snapshot(snapshot_observer, container, tenant_key, session_key)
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
        snapshot_observer=snapshot_observer,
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
        "media": media,
        "phase": phase,
        "measure": measure,
        "reply": reply,
        "first_token_reply": "".join(first_token_parts).strip(),
        "first_token_status": first_token_status,
        "first_token_detail": first_token_detail,
        "main_reply": "".join(reply_parts).strip() or reply,
        "error": error,
        "ttft_ms": capture.ttft_ms,
        "total_ms": capture.total_ms,
        "tools_called": capture.tools_called,
        "tools": [item.__dict__ for item in capture.tools],
        "prompt_captures": prompt_captures,
        "attention_captures": attention_captures,
        "runtime_tasks_created": runtime_tasks_created,
        "image_jobs_created": image_jobs_created,
        "cron_jobs_created": cron_jobs_created,
        "docs_before": before["docs"],
        "docs_after": after["docs"],
        "doc_delta": doc_delta,
        "topic_state_before": before.get("topic_state"),
        "topic_state_after": after.get("topic_state"),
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
        "memory_entries": after.get("memory_entries") or [],
        "memory_ledgers": after.get("memory_ledgers") or [],
        "dream_artifacts": after.get("dream_artifacts") or [],
        "dream_artifacts_created": _dream_artifacts_created(before, after),
        "snapshot_errors": _snapshot_errors(before, after),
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
    snapshot_observer: ScenarioSnapshotObserver,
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
        checks, unavailable = evaluate_observable_checks(
            wait_until,
            probe,
            snapshot_errors=probe.get("snapshot_errors") or [],
        )
        if not unavailable and checks and all(item.passed for item in checks):
            return after
        if time.monotonic() >= deadline:
            return after
        await asyncio.sleep(max(0.1, interval_s))
        after = await _snapshot(snapshot_observer, container, tenant_key, session_key)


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
        "first_token_reply": "",
        "first_token_status": "",
        "first_token_detail": "",
        "main_reply": reply,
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
        "topic_state_before": before.get("topic_state"),
        "topic_state_after": after.get("topic_state"),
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
        "memory_entries": after.get("memory_entries") or [],
        "memory_ledgers": after.get("memory_ledgers") or [],
        "dream_artifacts": after.get("dream_artifacts") or [],
        "dream_artifacts_created": _dream_artifacts_created(before, after),
        "snapshot_errors": _snapshot_errors(before, after),
    }


async def _memory_entries(container, tenant_key: str) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT topic, description, content, source, memory_type
              FROM agent.agent_memory_entries
             WHERE user_id = $1
               AND deleted = false
             ORDER BY source, topic
            """,
            tenant_key,
        )
    out: list[dict[str, Any]] = []
    for row in rows:
        topic = row["topic"]
        description = row["description"]
        content = row["content"]
        source = row["source"]
        memory_type = row["memory_type"]
        # is_skin 以 DB memory_type 列为准（seed/extract 都把 skin 写进该列），
        # 不靠扫文本——否则 column 形态的 skin 条目会被误判成非 skin。
        out.append({
            "topic": str(topic or ""),
            "description": str(description or ""),
            "content": str(content or ""),
            "source": str(source or ""),
            "memory_type": str(memory_type or "chitchat"),
            "is_skin": str(memory_type or "").strip() == "skin",
        })
    return out


async def _memory_ledgers(container, tenant_key: str) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT ledger_id, status, dream_status, metadata_json
              FROM agent.agent_memory_ledgers
             WHERE user_id = $1
               AND deleted = false
             ORDER BY created_at ASC
            """,
            tenant_key,
        )
    out: list[dict[str, Any]] = []
    for row in rows:
        ledger_id = row["ledger_id"]
        status = row["status"]
        dream_status = row["dream_status"]
        metadata_json = row["metadata_json"]
        try:
            metadata = json.loads(metadata_json) if metadata_json else {}
        except (TypeError, ValueError):
            metadata = {}
        out.append({
            "ledger_id": str(ledger_id or ""),
            "status": str(status or ""),
            "dream_status": str(dream_status or ""),
            "guardrail": metadata.get("guardrail") if isinstance(metadata, dict) else None,
        })
    return out


async def _dream_artifacts(container, tenant_key: str) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT title AS artifact_key, content_json, content_text AS content, created_at
              FROM agent.agent_subagent_artifacts
             WHERE user_id = $1
               AND title LIKE 'memory-ledger:%'
               AND deleted = false
             ORDER BY created_at ASC
            """,
            tenant_key,
        )
    return [
        {
            "artifact_key": str(row["artifact_key"] or ""),
            "status": str(((row["content_json"] or {}) if isinstance(row["content_json"], dict) else {}).get("status") or ""),
            "applied": bool(((row["content_json"] or {}) if isinstance(row["content_json"], dict) else {}).get("applied_at")),
            "content": str(row["content"] or ""),
        }
        for row in rows
    ]


async def _snapshot(
    observer: ScenarioSnapshotObserver,
    container,
    tenant_key: str,
    session_key: str,
) -> dict[str, Any]:
    topic_state_reader = None
    topic_repo = getattr(container, "topic_repo", None)
    if topic_repo is not None:
        async def _read_topic_state() -> Any:
            topic_state = await topic_repo.get(tenant_key)
            if topic_state is None and session_key != tenant_key:
                topic_state = await topic_repo.get(session_key)
            return topic_state

        topic_state_reader = _read_topic_state

    document_names = ("USER.md", "SOUL.md", "SKIN_DIARY_TODO.md")
    fields = [
        SnapshotField(
            name=f"document:{name}",
            reader=lambda name=name: container.doc_repo.get(tenant_key, name),
            default=None,
        )
        for name in document_names
    ]
    fields.extend([
        SnapshotField(
            name="runtime_tasks",
            reader=lambda: container.runtime_task_repo.list_recent(tenant_key=tenant_key, limit=100),
            default=[],
        ),
        SnapshotField(
            name="image_jobs",
            reader=lambda: _image_jobs(container, tenant_key),
            default=[],
        ),
        SnapshotField(
            name="cron_jobs",
            reader=lambda: _cron_jobs(container, tenant_key),
            default=[],
        ),
        SnapshotField(
            name=f"session:{session_key}",
            reader=lambda: _session_messages(container, tenant_key, session_key),
            default=_empty_session_snapshot(),
        ),
        SnapshotField(
            name=f"session:skin_diary:{tenant_key}",
            reader=lambda: _session_messages(container, tenant_key, f"skin_diary:{tenant_key}"),
            default=_empty_session_snapshot(),
        ),
        SnapshotField(
            name=f"session:deep_report:{tenant_key}",
            reader=lambda: _session_messages(container, tenant_key, f"deep_report:{tenant_key}"),
            default=_empty_session_snapshot(),
        ),
        SnapshotField(
            name="memory_entries",
            reader=lambda: _memory_entries(container, tenant_key),
            default=[],
        ),
        SnapshotField(
            name="memory_ledgers",
            reader=lambda: _memory_ledgers(container, tenant_key),
            default=[],
        ),
        SnapshotField(
            name="dream_artifacts",
            reader=lambda: _dream_artifacts(container, tenant_key),
            default=[],
        ),
    ])
    if topic_state_reader is not None:
        fields.append(SnapshotField(name="topic_state", reader=topic_state_reader, default=None))

    values, errors = await observer.capture(scope_key=tenant_key, fields=fields)
    docs = {}
    for name in document_names:
        content = values[f"document:{name}"]
        docs[name] = {
            "exists": content is not None,
            "chars": len(content or ""),
            "content": content or "",
        }
    if errors:
        logger.warning(
            "scenario.snapshot.degraded tenant={} session={} errors={}",
            tenant_key,
            session_key,
            [{"stage": item["stage"], "type": item["error_type"]} for item in errors],
        )

    return {
        "docs": docs,
        "runtime_tasks": values["runtime_tasks"],
        "topic_state": values.get("topic_state"),
        "image_jobs": values["image_jobs"],
        "cron_jobs": values["cron_jobs"],
        "skin_diary_results": [],
        "session": values[f"session:{session_key}"],
        "subagent_sessions": {
            "skin_diary": values[f"session:skin_diary:{tenant_key}"],
            "deep_report": values[f"session:deep_report:{tenant_key}"],
        },
        "memory_entries": values["memory_entries"],
        "memory_ledgers": values["memory_ledgers"],
        "dream_artifacts": values["dream_artifacts"],
        "snapshot_errors": errors,
    }


from script.runner.snapshots import (  # noqa: E402
    _doc_delta,
    _empty_session_snapshot,
    _image_jobs_created,
    _maybe_wrap_attention_capture,
    _maybe_wrap_prompt_capture,
    _new_session_messages,
    _prompt_content_kind,
    _prompt_content_to_text,
    _runtime_content_kind,
    _runtime_content_to_text,
    _runtime_media_ref,
    _runtime_tasks_created,
    _session_delta,
    _skin_diary_results_created,
    _snapshot_errors,
    _subagent_session_delta,
    _summarize_attention_packet,
    _summarize_attention_packets,
    _summarize_prompt_message,
    _summarize_prompt_messages,
    _summarize_runtime_prompt_item,
    _cron_jobs_created,
    _dream_artifacts_created,
)
from script.runner.reporting import (  # noqa: E402
    _compact_report_output,
    _compact_turn_for_report,
    _exception_summary,
    _render_dialogue_markdown,
    _write_scenario_failure_artifacts,
    _write_turn_artifacts,
)


async def _image_jobs(container, tenant_key: str) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT media_id AS job_id, session_id AS session_key, image_id,
                   media_url AS image_ref, focus, latest_analysis_status AS status,
                   latest_analysis_external_task_id AS external_job_id,
                   last_error, created_at, updated_at,
                   started_at, completed_at
              FROM agent.agent_media_assets
             WHERE user_id = $1
               AND media_type = 'image'
               AND deleted = false
             ORDER BY created_at DESC
             LIMIT 100
            """,
            tenant_key,
        )
    return [
        {
            "job_id": row["job_id"],
            "session_key": row["session_key"],
            "image_id": row["image_id"],
            "image_ref": row["image_ref"],
            "focus": row["focus"],
            "status": row["status"],
            "external_job_id": row["external_job_id"],
            "last_error": row["last_error"],
            "created_at": str(row["created_at"]) if row["created_at"] else None,
            "updated_at": str(row["updated_at"]) if row["updated_at"] else None,
            "started_at": str(row["started_at"]) if row["started_at"] else None,
            "completed_at": str(row["completed_at"]) if row["completed_at"] else None,
        }
        for row in rows
    ]


async def _cron_jobs(container, tenant_key: str) -> list[dict[str, Any]]:
    async with container.db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT cron_job_id, job_type, schedule_expr, next_run_at, payload_json,
                   status, last_run_at, created_at, updated_at
              FROM agent.agent_cron_jobs
             WHERE user_id = $1
               AND deleted = false
             ORDER BY created_at ASC
             LIMIT 100
            """,
            tenant_key,
        )
    return [
        {
            "id": row["cron_job_id"],
            "session_key": _json_dict(row["payload_json"]).get("session_key"),
            "cron_type": row["job_type"],
            "cron_expr": row["schedule_expr"],
            "interval_s": _json_dict(row["payload_json"]).get("interval_s"),
            "run_at": str(row["next_run_at"]) if row["next_run_at"] else None,
            "task": _json_dict(row["payload_json"]).get("task"),
            "status": row["status"],
            "last_run_at": str(row["last_run_at"]) if row["last_run_at"] else None,
            "created_at": str(row["created_at"]) if row["created_at"] else None,
            "updated_at": str(row["updated_at"]) if row["updated_at"] else None,
        }
        for row in rows
    ]


async def _session_messages(container, tenant_key: str, session_key: str) -> dict[str, Any]:
    async with container.db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT seq, role, tool_name, message_json, created_at
              FROM agent.agent_messages
             WHERE user_id = $1
               AND session_id = $2
               AND deleted = false
             ORDER BY seq ASC
            """,
            tenant_key,
            session_key,
        )

    messages = []
    for row in rows[-20:]:
        raw_message = row["message_json"]
        parsed = None
        if raw_message:
            try:
                parsed = json.loads(raw_message) if isinstance(raw_message, str) else raw_message
            except Exception:
                parsed = None
        content = parsed.get("content") if isinstance(parsed, dict) else None
        messages.append(
            {
                "seq": row["seq"],
                "role": row["role"],
                "tool_name": row["tool_name"],
                "content": content if isinstance(content, str) else "",
                "created_at": str(row["created_at"]) if row["created_at"] else None,
            }
        )

    return {
        "message_count": len(rows),
        "last_seq": rows[-1]["seq"] if rows else None,
        "recent_messages": messages,
    }


def _json_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


async def _shutdown_container(container) -> None:
    listener_registry = getattr(container, "_scenario_event_listeners", None) or {}
    for state in listener_registry.values():
        task = state.get("task")
        if task is not None:
            task.cancel()
    if listener_registry:
        await asyncio.gather(
            *[state.get("task") for state in listener_registry.values() if state.get("task") is not None],
            return_exceptions=True,
        )
    await container.stop()


def _default_run_dir(scenario_id: str = "") -> Path:
    # 时间戳精确到毫秒并带上 scenario id，避免并行启动的 runner 写进同一目录
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    suffix = f"_{_sanitize_lock_token(scenario_id)}" if scenario_id else ""
    return Path("script/logs") / f"run_{stamp}{suffix}"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


def _default_max_seconds() -> float:
    raw = str(os.getenv("SCENARIO_RUNNER_MAX_SECONDS") or "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return 1800.0


async def _run_scenario_with_timeout(
    scenario: Path,
    *,
    run_dir: Path | None,
    max_seconds: float,
) -> dict[str, Any]:
    task = asyncio.create_task(run_scenario(scenario, run_dir=run_dir))
    if max_seconds <= 0:
        return await task
    done, _ = await asyncio.wait({task}, timeout=max_seconds)
    if task in done:
        return task.result()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    raise ScenarioDeadlineExceeded(max_seconds)


from script.runner.process_lock import (
    ScenarioDeadlineExceeded,
    _kill_stale_scenario_runners,
    _runner_process_lock,
    _sanitize_lock_token,
    _scenario_runner_pids,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one automation scenario")
    parser.add_argument("--scenario", required=True, help="Path to scenario YAML")
    parser.add_argument("--run-dir", default=None, help="Output directory")
    parser.add_argument(
        "--max-seconds",
        type=float,
        default=_default_max_seconds(),
        help="Maximum scenario runtime before forced shutdown; use 0 to disable",
    )
    parser.add_argument(
        "--kill-stale",
        action="store_true",
        help="Terminate other local script.runner.runner processes before starting",
    )
    args = parser.parse_args()

    start = time.perf_counter()
    scenario_token = Path(args.scenario).stem
    with _runner_process_lock(kill_stale=bool(args.kill_stale), scenario_token=scenario_token):
        try:
            result = asyncio.run(
                _run_scenario_with_timeout(
                    Path(args.scenario),
                    run_dir=Path(args.run_dir) if args.run_dir else None,
                    max_seconds=float(args.max_seconds or 0),
                )
            )
        except ScenarioDeadlineExceeded as exc:
            elapsed = time.perf_counter() - start
            print(
                f"scenario timed out after {elapsed:.1f}s "
                f"(max_seconds={exc.max_seconds:.1f})",
                file=sys.stderr,
            )
            raise SystemExit(124) from exc
    print(f"verdict={result['verdict']} elapsed={time.perf_counter() - start:.1f}s")
    if result["verdict"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
