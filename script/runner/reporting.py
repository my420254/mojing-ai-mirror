"""Compact reporting and markdown artifact rendering for scenario runner."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from script.runner.reporter import write_report
from script.runner.snapshots import (
    _prompt_content_kind,
    _prompt_content_to_text,
    _runtime_content_kind,
    _runtime_content_to_text,
)


_ATTENTION_REPORT_SOURCES: dict[str, dict[str, Any]] = {
    "evidence_retrieval_hint": {
        "provider": "EvidenceAttentionProvider",
        "placement": "before_last_user",
        "lifetime": "one_turn",
        "priority": 12,
        "markers": ("【需要补充证据】",),
    },
    "image_upload_state": {
        "provider": "ImageUploadAttentionProvider",
        "placement": "after_history",
        "lifetime": "one_turn",
        "priority": 10,
        "markers": ("【本轮图片状态】",),
    },
    "topic_reminder": {
        "provider": "TopicAttentionProvider",
        "placement": "before_last_user",
        "lifetime": "until_changed",
        "priority": 20,
        "markers": ("【当前正在聊】", "【代聊点】", "当前用户状态偏【"),
    },
    "first_token_opener": {
        "provider": "scenario_runtime",
        "placement": "tail",
        "lifetime": "one_turn",
        "priority": 70,
        "markers": (
            "【本轮你已经发送给用户的第一句回复】",
            "【已发送给用户的接话短句】",
            "【本轮已经发送给用户的开场白】",
        ),
    },
}


def _compact_report_output(output: dict[str, Any]) -> dict[str, Any]:
    report = {
        "report_format": "scenario_compact_v2",
        "scenario": output.get("scenario"),
        "agent": output.get("agent"),
        "tenant_key": output.get("tenant_key"),
        "session_key": output.get("session_key"),
        "verdict": output.get("verdict"),
        "turns": [
            _compact_turn_for_report(turn)
            for turn in output.get("turns", [])
            if isinstance(turn, dict)
        ],
        "dialogue_path": output.get("dialogue_path"),
    }
    if output.get("failure_phase") is not None:
        report["failure_phase"] = output.get("failure_phase")
    if output.get("error") is not None:
        report["error"] = output.get("error")
    return report


def _compact_turn_for_report(turn: dict[str, Any]) -> dict[str, Any]:
    topic_before = turn.get("topic_state_before")
    topic_after = turn.get("topic_state_after")
    return {
        "turn": turn.get("turn"),
        "user": turn.get("user"),
        "media": turn.get("media") or [],
        "phase": turn.get("phase"),
        "measure": turn.get("measure"),
        "verdict": turn.get("verdict"),
        "error": turn.get("error"),
        "timing": {
            "ttft_ms": turn.get("ttft_ms"),
            "total_ms": turn.get("total_ms"),
            "first_token_status": turn.get("first_token_status"),
            "first_token_detail": turn.get("first_token_detail"),
        },
        "reply_preview": _truncate_debug_text(str(turn.get("reply") or ""), 1600),
        "first_token_reply": str(turn.get("first_token_reply") or ""),
        "tools_called": turn.get("tools_called") or [],
        "tools": [_compact_tool_call(item) for item in turn.get("tools") or []],
        "runtime_tasks_created": _compact_runtime_tasks(turn.get("runtime_tasks_created") or [], limit=50),
        "business_jobs": {
            "image_jobs_created": _compact_items(
                turn.get("image_jobs_created") or [],
                keys=(
                    "job_id", "session_key", "image_id", "focus", "status",
                    "external_job_id", "last_error", "created_at", "updated_at",
                    "started_at", "completed_at",
                ),
                limit=20,
            ),
            "cron_jobs_created": _compact_items(
                turn.get("cron_jobs_created") or [],
                keys=("id", "session_key", "cron_type", "interval_s", "run_at", "task", "status"),
                limit=20,
            ),
            "skin_diary_results_created": _compact_items(
                turn.get("skin_diary_results_created") or [],
                keys=("id", "state", "summary", "analyzed_at", "create_time", "creator"),
                limit=10,
            ),
        },
        "state_changes": {
            "docs_changed": _docs_changed(turn.get("doc_delta") or {}),
            "topic_changed": topic_before != topic_after,
            "topic_state_after": _compact_topic_state(topic_after),
            "topic_reminder_after": _build_topic_reminder_preview(topic_after),
            "session_delta": turn.get("session_delta") or {},
            "subagent_session_delta": turn.get("subagent_session_delta") or {},
        },
        "snapshot_errors": turn.get("snapshot_errors") or [],
        "prompt": _compact_prompt_captures_for_report(
            turn.get("prompt_captures") or [],
            full=turn.get("turn") == 1,
        ),
        "attention": _compact_attention_captures_for_report(
            turn.get("attention_captures") or [],
        ),
        "hard_assertions": turn.get("hard_assertions") or [],
        "soft_checks": turn.get("soft_checks") or [],
    }


def _session_delta_assistant_log_lines(turn: dict[str, Any]) -> list[str]:
    """Surface persisted assistant messages that arrived during post-turn waits."""
    reply = str(turn.get("reply") or "")
    lines: list[str] = []
    session_delta = turn.get("session_delta") or {}
    messages = session_delta.get("new_messages") or []
    for msg in messages:
        if str(msg.get("role") or "") != "assistant":
            continue
        content = str(msg.get("content") or "").strip()
        if not content:
            continue
        # The normal turn response is already represented by reply_preview. These
        # lines are mainly for background activations saved while wait_until polls.
        if content in reply:
            continue
        seq = msg.get("seq")
        tool_name = str(msg.get("tool_name") or "").strip()
        label = "SESSION assistant"
        if tool_name:
            label = f"{label} tool={tool_name}"
        lines.append(f"  {label} seq={seq} text={_truncate_debug_text(content, 240)}")
    return lines


def _compact_tool_call(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {"raw": str(item)}
    out = {
        key: item.get(key)
        for key in ("tool_name", "ok", "duration_ms", "tool_call_id", "action", "status", "error")
        if item.get(key) not in (None, "", {})
    }
    arguments = item.get("arguments")
    if arguments not in (None, "", {}, []):
        out["arguments"] = arguments
    result = item.get("result")
    if isinstance(result, dict):
        out["result"] = {
            key: value
            for key, value in result.items()
            if value not in (None, "", {}, [])
        }
    elif result not in (None, ""):
        out["result"] = result
    return out


def _compact_runtime_tasks(items: list[dict[str, Any]], *, limit: int) -> list[dict[str, Any]]:
    return _compact_items(
        items,
        keys=(
            "task_id", "task_type", "stream_name", "status", "attempt", "max_attempts",
            "queue_message_id", "claimed_by", "scope_key", "last_error",
            "created_at", "updated_at", "completed_at",
        ),
        limit=limit,
    )


def _compact_items(
    items: list[Any],
    *,
    keys: tuple[str, ...],
    limit: int,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in items[:limit]:
        if not isinstance(item, dict):
            out.append({"raw": str(item)})
            continue
        compact = {
            key: _compact_scalar(item.get(key))
            for key in keys
            if item.get(key) not in (None, "", {}, [])
        }
        out.append(compact)
    return out


def _compact_scalar(value: Any) -> Any:
    if isinstance(value, str):
        return _truncate_debug_text(value, 500)
    return value


def _docs_changed(doc_delta: dict[str, Any]) -> list[dict[str, Any]]:
    changed: list[dict[str, Any]] = []
    for name, info in (doc_delta.get("docs") or {}).items():
        if not isinstance(info, dict) or not info.get("changed"):
            continue
        changed.append({
            "name": name,
            "before_chars": info.get("before_chars"),
            "after_chars": info.get("after_chars"),
        })
    return changed


def _compact_topic_state(state: Any) -> dict[str, Any] | None:
    if not isinstance(state, dict):
        return None
    topics = state.get("topics") or {}
    if not isinstance(topics, dict):
        topics = {}
    compact_topics: dict[str, Any] = {}
    for label, info in topics.items():
        if not isinstance(info, dict):
            continue
        compact_topics[str(label)] = {
            key: info.get(key)
            for key in ("status", "pending_kind", "turns", "last_turn", "first_pending_turn", "hook")
            if info.get(key) not in (None, "", {}, [])
        }
    return {
        "total_turns": state.get("total_turns"),
        "last_reminder_turn": state.get("last_reminder_turn"),
        "last_memory_extract_turn": state.get("last_memory_extract_turn"),
        "mood": state.get("mood"),
        "topics": compact_topics,
    }


def _build_topic_reminder_preview(state: Any) -> str:
    if not isinstance(state, dict):
        return ""
    try:
        from Mojing.agent.cold_path import build_reminder
        return _truncate_debug_text(build_reminder(state), 1600)
    except Exception:
        return ""


def _compact_prompt_captures_for_report(
    captures: list[dict[str, Any]],
    *,
    full: bool,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for capture in captures:
        if not isinstance(capture, dict):
            continue
        messages = capture.get("messages") or []
        if not isinstance(messages, list):
            messages = []
        out.append({
            "call": capture.get("call"),
            "message_count": capture.get("message_count"),
            "attention_detected": capture.get("attention_detected") or {},
            "attention_packets": _attention_packets_from_prompt(messages),
            "messages": _compact_prompt_messages_for_report(messages, full=full),
        })
    return out


def _compact_attention_captures_for_report(captures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for capture in captures:
        if not isinstance(capture, dict):
            continue
        packets = capture.get("packets") or []
        compact_packets: list[dict[str, Any]] = []
        for packet in packets:
            if not isinstance(packet, dict):
                continue
            compact_packets.append({
                "source": packet.get("source"),
                "placement": packet.get("placement"),
                "lifetime": packet.get("lifetime"),
                "role": packet.get("role"),
                "priority": packet.get("priority"),
                "content_kind": packet.get("content_kind"),
                "content_chars": packet.get("content_chars"),
                "content_preview": _truncate_debug_text(
                    str(packet.get("content_preview") or ""),
                    3000,
                ),
                "metadata": packet.get("metadata") or {},
            })
        out.append({
            "call": capture.get("call"),
            "packets": compact_packets,
        })
    return out


def _attention_packets_from_prompt(messages: list[Any]) -> list[dict[str, Any]]:
    joined_messages = [
        item for item in messages
        if isinstance(item, dict)
    ]
    out: list[dict[str, Any]] = []
    for source, spec in _ATTENTION_REPORT_SOURCES.items():
        preview = _find_attention_preview(joined_messages, spec.get("markers") or ())
        out.append({
            "source": source,
            "provider": spec.get("provider"),
            "placement": spec.get("placement"),
            "lifetime": spec.get("lifetime"),
            "priority": spec.get("priority"),
            "emitted": bool(preview),
            "content_preview": preview,
        })
    return out


def _find_attention_preview(messages: list[dict[str, Any]], markers: tuple[str, ...]) -> str:
    for item in messages:
        text = str(item.get("text_preview") or "")
        if any(marker in text for marker in markers):
            return _truncate_debug_text(text, 1200)
    return ""


def _compact_prompt_messages_for_report(messages: list[Any], *, full: bool) -> list[dict[str, Any]]:
    normalized = [item for item in messages if isinstance(item, dict)]
    if full:
        return normalized

    last_user_idx = None
    for item in normalized:
        if item.get("role") == "user":
            last_user_idx = item.get("idx")

    compact: list[dict[str, Any]] = []
    for item in normalized:
        idx = item.get("idx")
        role = item.get("role")
        source = _attention_source_for_text(str(item.get("text_preview") or ""))
        has_main_system_cache = bool(item.get("stable_prefix_chars") or item.get("dynamic_tail_chars"))
        has_tool_calls = bool(item.get("tool_calls"))
        keep = (
            has_main_system_cache
            or bool(source)
            or has_tool_calls
            or role == "tool"
            or idx == last_user_idx
        )
        if not keep:
            continue
        compact_item: dict[str, Any] = {
            "idx": idx,
            "role": role,
            "item_type": item.get("item_type"),
            "content_kind": item.get("content_kind"),
        }
        if has_main_system_cache:
            compact_item["stable_prefix_chars"] = item.get("stable_prefix_chars")
            compact_item["dynamic_tail_chars"] = item.get("dynamic_tail_chars")
            compact_item["dynamic_tail_preview"] = item.get("dynamic_tail_preview")
            compact_item["stable_prefix_full"] = item.get("stable_prefix_full")
            compact_item["dynamic_tail_full"] = item.get("dynamic_tail_full")
            compact_item["text_full"] = item.get("text_full")
        elif source:
            compact_item["attention_source"] = source
            compact_item["text_preview"] = item.get("text_preview")
            compact_item["text_full"] = item.get("text_full")
        else:
            compact_item["text_preview"] = _truncate_debug_text(
                str(item.get("text_preview") or ""),
                1600,
            )
            compact_item["text_full"] = item.get("text_full")
        if has_tool_calls:
            compact_item["tool_calls"] = item.get("tool_calls")
        if item.get("media"):
            compact_item["media"] = item.get("media")
        compact.append(compact_item)
    return compact


def _attention_source_for_text(text: str) -> str:
    for source, spec in _ATTENTION_REPORT_SOURCES.items():
        if any(marker in text for marker in spec.get("markers") or ()):
            return source
    return ""


def _truncate_debug_text(text: str, max_chars: int) -> str:
    text = str(text or "")
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n...[truncated {len(text) - max_chars} chars]"


async def _capture_first_token_prompt(
    first_token_agent: Any,
    *,
    tenant_key: str,
    session_key: str,
    user_message: str,
    history: list[Any],
    consolidated_from: int,
    history_offset: int | None = None,
    agent_lane: str | None = None,
    prompt_surface: str = "app",
) -> dict[str, Any] | None:
    if not getattr(first_token_agent, "enabled", False):
        return None
    if not str(user_message or "").strip():
        return None

    resolved_lane = _normalize_agent_lane(agent_lane or _infer_agent_lane(session_key))
    system_prompt, prompt_fingerprint = first_token_agent._prompt_for_lane(resolved_lane, prompt_surface)
    if not system_prompt.strip():
        return None

    shared = _build_shared_context(
        history,
        consolidated_from=consolidated_from,
        history_offset=history_offset,
    )
    del tenant_key, prompt_fingerprint
    messages = first_token_agent._build_input(
        shared,
        user_message,
        system_prompt,
        agent_lane=resolved_lane,
        prompt_surface=prompt_surface,
    )
    return {
        "agent_lane": resolved_lane,
        "cache_mode": "prefix",
        "context_version": shared.context_version,
        "active_window_chars": len(shared.active_window_text),
        "last_reply_chars": len(shared.last_assistant_reply),
        "messages": _summarize_prompt_messages(
            messages,
            call_no=1,
            max_chars=50000,
        ),
    }


def _render_prompt_capture_markdown(title: str, capture: dict[str, Any]) -> str:
    lines: list[str] = [title, ""]
    if capture.get("agent_lane"):
        lines.append(f"agent_lane: {capture.get('agent_lane')}")
    if capture.get("cache_hit") is not None:
        lines.append(f"cache_hit: {capture.get('cache_hit')}")
    if capture.get("cache_mode"):
        lines.append(f"cache_mode: {capture.get('cache_mode')}")
    if capture.get("previous_response_id"):
        lines.append(f"previous_response_id: {capture.get('previous_response_id')}")
    if capture.get("context_version") is not None:
        lines.append(f"context_version: {capture.get('context_version')}")
    lines.append(f"message_count: {((capture.get('messages') or {}).get('message_count') if isinstance(capture.get('messages'), dict) else capture.get('message_count'))}")
    lines.append("")

    messages_block = capture.get("messages") if isinstance(capture.get("messages"), dict) else capture
    if isinstance(messages_block, dict):
        attention_detected = messages_block.get("attention_detected")
        if attention_detected:
            lines.append(f"attention_detected: {json.dumps(attention_detected, ensure_ascii=False)}")
            lines.append("")
        messages = messages_block.get("messages") or []
    else:
        messages = []

    lines.append("Messages")
    for item in messages:
        if not isinstance(item, dict):
            continue
        item_type = item.get("item_type")
        suffix = f" type={item_type}" if item_type else ""
        lines.append(f"idx={item.get('idx')} role={item.get('role')}{suffix}")
        if item.get("stable_prefix_full"):
            lines.append("stable_prefix_full")
            lines.append(str(item.get("stable_prefix_full") or ""))
        if item.get("dynamic_tail_full"):
            lines.append("")
            lines.append("dynamic_tail_full")
            lines.append(str(item.get("dynamic_tail_full") or ""))
        if item.get("text_full") and not item.get("stable_prefix_full"):
            lines.append("text_full")
            lines.append(str(item.get("text_full") or ""))
        tool_calls = item.get("tool_calls") or []
        if tool_calls:
            lines.append("")
            lines.append("tool_calls")
            lines.append(json.dumps(tool_calls, ensure_ascii=False, indent=2))
        media = item.get("media") or []
        if media:
            lines.append("")
            lines.append("media")
            lines.append(json.dumps(media, ensure_ascii=False, indent=2))
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _render_turn_review_markdown(turn: dict[str, Any]) -> str:
    topic_after = turn.get("topic_state_after")
    lines = [
        f"turn: {turn.get('turn')}",
        f"user: {turn.get('user')}",
        f"ttft_ms: {turn.get('ttft_ms')}",
        f"total_ms: {turn.get('total_ms')}",
        "",
        "first_token_reply",
        str(turn.get("first_token_reply") or ""),
        "",
        "main_reply",
        str(turn.get("main_reply") or ""),
        "",
        "reply",
        str(turn.get("reply") or ""),
        "",
        f"tools_called: {json.dumps(turn.get('tools_called') or [], ensure_ascii=False)}",
    ]
    tools = turn.get("tools") or []
    if tools:
        lines.extend(["", "tools"])
        for tool in tools:
            lines.append(json.dumps(tool, ensure_ascii=False, indent=2, default=str))
    runtime_tasks_created = turn.get("runtime_tasks_created") or []
    if runtime_tasks_created:
        lines.extend(["", "runtime_tasks_created"])
        for item in runtime_tasks_created:
            lines.append(json.dumps(item, ensure_ascii=False, indent=2, default=str))
    doc_delta = turn.get("doc_delta") or {}
    lines.extend(["", "postprocess_doc_delta", json.dumps(doc_delta, ensure_ascii=False, indent=2, default=str)])
    lines.extend([
        "",
        "topic_state_after",
        json.dumps(_compact_topic_state(topic_after), ensure_ascii=False, indent=2, default=str),
        "",
        "topic_reminder_after",
        _build_topic_reminder_preview(topic_after),
    ])
    return "\n".join(lines).strip() + "\n"


def _render_dialogue_markdown(output: dict[str, Any]) -> str:
    lines = [
        f"# Dialogue Log: {output.get('scenario')}",
        "",
        f"- verdict: {output.get('verdict')}",
        f"- agent: {output.get('agent')}",
        f"- tenant_key: {output.get('tenant_key')}",
        f"- session_key: {output.get('session_key')}",
    ]
    if output.get("failure_phase"):
        lines.append(f"- failure_phase: {output.get('failure_phase')}")
    if output.get("error"):
        lines.append(f"- error: {output.get('error')}")

    for turn in output.get("turns") or []:
        if not isinstance(turn, dict):
            continue
        lines.extend([
            "",
            f"## Turn {turn.get('turn')}",
            "",
            f"- verdict: {turn.get('verdict')}",
            f"- ttft_ms: {turn.get('ttft_ms')}",
            f"- total_ms: {turn.get('total_ms')}",
            "",
        ])
        _append_dialogue_input(lines, turn)
        lines.extend([
            "",
            "### Assistant",
            str(turn.get("reply") or "").strip() or "-",
            "",
            "### Tool Calls",
        ])
        tools = turn.get("tools") or []
        if tools:
            lines.extend(_format_dialogue_tools(tools))
        else:
            lines.append("- none")

        runtime_tasks_created = turn.get("runtime_tasks_created") or []
        if runtime_tasks_created:
            lines.extend(["", "### Runtime Tasks Created"])
            for task in runtime_tasks_created:
                lines.append(_format_dialogue_runtime_task(task))

        hard_assertions = turn.get("hard_assertions") or []
        if hard_assertions:
            passed = sum(1 for item in hard_assertions if isinstance(item, dict) and item.get("passed"))
            lines.extend([
                "",
                "### Hard Assertions",
                f"- {passed}/{len(hard_assertions)} passed",
            ])

    return "\n".join(lines).strip() + "\n"


def _append_dialogue_input(lines: list[str], turn: dict[str, Any]) -> None:
    user = str(turn.get("user") or "")
    if user.startswith("[设备/系统事件]"):
        lines.append("### System Event")
        lines.append(user)
    else:
        lines.append("### User")
        lines.append(user)

    media = turn.get("media") or []
    if media:
        lines.extend(["", "### Media"])
        for item in media:
            if isinstance(item, dict):
                url = item.get("url") or item.get("source") or item.get("image_url")
                lines.append(f"- {url or json.dumps(item, ensure_ascii=False, default=str)}")
            else:
                lines.append(f"- {item}")


def _format_dialogue_tools(tools: list[Any]) -> list[str]:
    lines: list[str] = []
    for tool in tools:
        if not isinstance(tool, dict):
            lines.append(f"- {tool}")
            continue
        segments = [str(tool.get("tool_name") or "unknown_tool")]
        arguments = tool.get("arguments")
        if arguments not in (None, {}, [], ""):
            segments.append(f"args={json.dumps(arguments, ensure_ascii=False, default=str)}")
        for key in ("action", "status", "ok"):
            if tool.get(key) not in (None, "", {}, []):
                segments.append(f"{key}={tool.get(key)}")
        result = tool.get("result")
        if isinstance(result, dict):
            focus = result.get("message_focus")
            if focus:
                segments.append(f"focus={focus}")
        lines.append("- " + " | ".join(segments))
    return lines


def _format_dialogue_runtime_task(task: Any) -> str:
    if not isinstance(task, dict):
        return f"- {task}"
    task_type = task.get("task_type") or "task"
    status = task.get("status") or "unknown"
    task_id = task.get("task_id") or "-"
    tool_name = task.get("tool_name")
    suffix = f", tool={tool_name}" if tool_name else ""
    return f"- {task_type}({status}) id={task_id}{suffix}"


def _write_turn_artifacts(run_dir: Path, output: dict[str, Any]) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    dialogue_path = run_dir / "dialogue.md"
    dialogue_path.write_text(_render_dialogue_markdown(output), encoding="utf-8")
    output["dialogue_path"] = str(dialogue_path)

    for turn in output.get("turns") or []:
        if not isinstance(turn, dict):
            continue
        turn_no = int(turn.get("turn") or 0)
        if turn_no <= 0:
            continue
        review_path = run_dir / f"turn{turn_no}_review.md"
        review_path.write_text(_render_turn_review_markdown(turn), encoding="utf-8")

        first_token_capture = turn.get("first_token_prompt_capture")
        if isinstance(first_token_capture, dict):
            first_token_path = run_dir / f"turn{turn_no}_first_token_FULL_PROMPT.md"
            first_token_path.write_text(
                _render_prompt_capture_markdown("First Token Prompt", first_token_capture),
                encoding="utf-8",
            )

        for capture in turn.get("prompt_captures") or []:
            if not isinstance(capture, dict):
                continue
            call_no = int(capture.get("call") or 0)
            if call_no <= 0:
                continue
            prompt_path = run_dir / f"turn{turn_no}_call{call_no}_FULL_PROMPT.md"
            prompt_path.write_text(
                _render_prompt_capture_markdown(f"Call {call_no}", capture),
                encoding="utf-8",
            )


def _write_scenario_failure_artifacts(
    run_dir: Path,
    *,
    log: RunLogger,
    scenario_id: str,
    agent: str,
    tenant_key: str,
    session_key: str,
    failure_phase: str,
    error: str,
    turns: list[dict[str, Any]],
) -> None:
    output = {
        "scenario": scenario_id,
        "agent": agent,
        "tenant_key": tenant_key,
        "session_key": session_key,
        "verdict": "FAIL",
        "failure_phase": failure_phase,
        "error": error,
        "turns": turns,
    }
    try:
        _write_turn_artifacts(run_dir, output)
        report_path = write_report(run_dir, _compact_report_output(output))
        log.write(
            f"SCENARIO FAILURE REPORT {scenario_id} "
            f"phase={failure_phase} report={report_path}"
        )
    except Exception as artifact_exc:
        log.write(
            "SCENARIO FAILURE ARTIFACTS FAILED "
            f"error={_exception_summary(artifact_exc)}"
        )


def _exception_summary(exc: BaseException) -> str:
    detail = str(exc).strip() or repr(exc)
    return f"{type(exc).__name__}: {detail}"

