"""ColdPathHook — extract durable obligations after a completed turn.

The cold path no longer produces topic reminders. It only extracts explicit
user todos and agent commitments that may need to be dispatched after a future
dependency becomes true.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from loguru import logger

from simpleclaw.harness.hooks import PostrunHook, TurnContext
from simpleclaw.llm.base import LLMProvider
from simpleclaw.llm.chunks import TextChunk
from simpleclaw.runtime.task_protocol import TaskExecutionResult

from Mojing.runtime.obligations import (
    ACTION_GENERATE_DEEP_REPORT,
    ACTION_GENERATE_SKIN_DIARY,
    DEPENDENCY_IMAGE_ANALYSIS_SUCCEEDED,
)
from Mojing.storage.obligation_repo import ObligationRepository

_COLD_PATH_PROMPT_PATH = Path(__file__).parent.parent / "workspace" / "cold_path.md"
_SPLIT_MARKER = "===SPLIT_SYSTEM_USER==="
_CACHE_EXPIRE_S = 2 * 24 * 60 * 60
_COLD_PATH_WINDOW_TURNS = 10


def _load_split_prompt(path: Path) -> tuple[str, str]:
    if not path.exists():
        return "", ""
    text = path.read_text(encoding="utf-8").strip()
    if _SPLIT_MARKER not in text:
        return text, ""
    system_part, user_part = text.split(_SPLIT_MARKER, 1)
    return system_part.strip(), user_part.strip()


class ColdPathHook(PostrunHook):
    """Extract obligations from the latest completed turn."""

    def __init__(
        self,
        llm: LLMProvider,
        obligation_repo: ObligationRepository,
        *,
        cache_repo: Any | None = None,
        cache_window_turns: int = _COLD_PATH_WINDOW_TURNS,
    ) -> None:
        self._llm = llm
        self._obligation_repo = obligation_repo
        self._cache_repo = cache_repo
        self._cache_window_turns = max(1, int(cache_window_turns or _COLD_PATH_WINDOW_TURNS))
        self._system_prompt, self._user_template = _load_split_prompt(_COLD_PATH_PROMPT_PATH)
        self._prompt_fingerprint = _hash(self._system_prompt)

    async def on_turn_end(self, ctx: TurnContext) -> TaskExecutionResult:
        try:
            return await self._run(ctx)
        except Exception as exc:
            logger.warning(
                "cold path obligation extraction failed tenant={} session={}：{}",
                ctx.tenant_key,
                ctx.session_key,
                exc,
            )
            return TaskExecutionResult.failed(
                f"cold path failed: {exc}",
                summary="cold path obligation extraction failed",
            )

    async def _run(self, ctx: TurnContext) -> TaskExecutionResult:
        if not self._system_prompt or not self._user_template:
            return TaskExecutionResult.noop(summary="cold path prompt missing")

        user_content = _fill_user_template(
            template=self._user_template,
            user_message=ctx.user_message,
            assistant_reply=ctx.assistant_reply,
            first_token_reply=ctx.first_token_reply,
            main_assistant_reply=ctx.main_assistant_reply,
            media=ctx.media,
            tool_calls=ctx.tool_calls,
            tool_results=ctx.tool_results,
            tool_invocations=ctx.tool_invocations,
            runtime_tasks=ctx.runtime_tasks,
        )
        raw = await self._complete_obligation_extract(ctx=ctx, user_content=user_content)
        if not raw:
            return TaskExecutionResult.noop(summary="cold path returned empty output")

        data = _parse_json_safe(raw)
        if data is None:
            raise RuntimeError(f"cold path returned invalid JSON: {raw[:120]}")

        created, cancelled = await self._apply_obligation_result(ctx, data)
        if created or cancelled:
            return TaskExecutionResult.succeeded(
                summary=f"obligations created={created} cancelled={cancelled}",
                details={
                    "obligations_created": created,
                    "obligations_cancelled": cancelled,
                },
            )
        return TaskExecutionResult.noop(summary="no obligations extracted")

    async def _complete_obligation_extract(self, *, ctx: TurnContext, user_content: str) -> str:
        if self._cache_repo is None or not hasattr(self._llm, "complete_session"):
            return await _llm_complete_system_user(
                self._llm,
                system=self._system_prompt,
                user=user_content,
                max_tokens=400,
            )

        try:
            return await _llm_complete_cold_path_session(
                self._llm,
                cache_repo=self._cache_repo,
                system=self._system_prompt,
                user=user_content,
                prompt_fingerprint=self._prompt_fingerprint,
                tenant_key=ctx.tenant_key,
                session_key=ctx.session_key,
                max_tokens=400,
                window_turns=self._cache_window_turns,
            )
        except Exception as exc:
            logger.warning(
                "cold_path session cache failed tenant={} session={} fallback=prefix err={}",
                ctx.tenant_key,
                ctx.session_key,
                exc,
            )
            return await _llm_complete_system_user(
                self._llm,
                system=self._system_prompt,
                user=user_content,
                max_tokens=400,
            )

    async def _apply_obligation_result(self, ctx: TurnContext, data: dict[str, Any]) -> tuple[int, int]:
        created = 0
        cancelled = 0

        for item in _normalize_obligation_items(data.get("obligations")):
            action_type = item["action_type"]
            if _action_already_submitted(ctx, action_type):
                cancelled += await self._obligation_repo.cancel_pending(
                    tenant_key=ctx.tenant_key,
                    session_key=ctx.session_key,
                    action_type=action_type,
                )
                continue
            dependency_type = item.get("dependency_type") or ""
            existing = await self._obligation_repo.find_pending_action(
                tenant_key=ctx.tenant_key,
                session_key=ctx.session_key,
                action_type=action_type,
                dependency_type=dependency_type,
            )
            if existing:
                continue
            evidence = _build_evidence(ctx, item)
            payload = _build_payload(ctx, item)
            dedupe_key = _dedupe_key(
                tenant_key=ctx.tenant_key,
                session_key=ctx.session_key,
                action_type=action_type,
                dependency_type=dependency_type,
                evidence=evidence,
            )
            record = await self._obligation_repo.create_pending(
                tenant_key=ctx.tenant_key,
                session_key=ctx.session_key,
                action_type=action_type,
                dependency_type=dependency_type,
                payload=payload,
                evidence=evidence,
                dedupe_key=dedupe_key,
            )
            if record and str(record.get("status") or "") == "pending":
                created += 1

        for action_type in _normalize_cancel_items(data.get("cancel")):
            cancelled += await self._obligation_repo.cancel_pending(
                tenant_key=ctx.tenant_key,
                session_key=ctx.session_key,
                action_type=action_type,
            )

        return created, cancelled


def _fill_user_template(
    *,
    template: str,
    user_message: str,
    assistant_reply: str,
    first_token_reply: str = "",
    main_assistant_reply: str = "",
    media: list[str] | None = None,
    tool_calls: list[dict] | None = None,
    tool_results: list[dict] | None = None,
    tool_invocations: list[dict] | None = None,
    runtime_tasks: list[dict] | None = None,
    **_: Any,
) -> str:
    media_signal = f"用户在本轮上传了 {len(media)} 张图片" if media else "无"
    tool_facts = _tool_facts_text(
        tool_calls=tool_calls or [],
        tool_results=tool_results or [],
        tool_invocations=tool_invocations or [],
        runtime_tasks=runtime_tasks or [],
    )
    return (
        template
        .replace("<<<MEDIA_SIGNAL>>>", media_signal)
        .replace("<<<USER_MESSAGE>>>", user_message or "")
        .replace("<<<ASSISTANT_REPLY>>>", assistant_reply or "")
        .replace("<<<FIRST_TOKEN_REPLY>>>", first_token_reply or "")
        .replace("<<<MAIN_ASSISTANT_REPLY>>>", main_assistant_reply or assistant_reply or "")
        .replace("<<<TOOL_FACTS>>>", tool_facts)
    )


def _tool_facts_text(
    *,
    tool_calls: list[dict],
    tool_results: list[dict],
    tool_invocations: list[dict],
    runtime_tasks: list[dict],
) -> str:
    facts = {
        "tool_calls": _shorten_list(tool_calls, limit=12),
        "tool_results": _shorten_list(tool_results, limit=12),
        "tool_invocations": _shorten_list(tool_invocations, limit=20),
        "runtime_tasks": _shorten_list(runtime_tasks, limit=20),
    }
    return json.dumps(facts, ensure_ascii=False, default=str)[:6000]


def _shorten_list(items: list[dict], *, limit: int) -> list[dict]:
    return [dict(item) for item in items[:limit] if isinstance(item, dict)]


def _normalize_obligation_items(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        action_type = str(item.get("action_type") or "").strip()
        dependency_type = str(item.get("dependency_type") or "").strip()
        if action_type not in _SUPPORTED_OBLIGATION_ACTIONS:
            continue
        if dependency_type != DEPENDENCY_IMAGE_ANALYSIS_SUCCEEDED:
            continue
        result.append({
            "action_type": action_type,
            "dependency_type": dependency_type,
            "evidence": item.get("evidence"),
            "payload": item.get("payload"),
        })
    return result


def _normalize_cancel_items(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    for item in raw:
        action_type = ""
        if isinstance(item, str):
            action_type = item.strip()
        elif isinstance(item, dict):
            action_type = str(item.get("action_type") or "").strip()
        if action_type in _SUPPORTED_OBLIGATION_ACTIONS:
            result.append(action_type)
    return result


def _action_already_submitted(ctx: TurnContext, action_type: str) -> bool:
    """Return True when this turn already submitted the same executable action."""
    if action_type not in _SUPPORTED_OBLIGATION_ACTIONS:
        return False

    if action_type == ACTION_GENERATE_DEEP_REPORT:
        return _deep_report_already_submitted(ctx)

    for invocation in ctx.tool_invocations or []:
        if not isinstance(invocation, dict):
            continue
        tool_name = str(invocation.get("tool_name") or "").strip()
        status = str(invocation.get("status") or "").strip().lower()
        if tool_name not in {"generate_skin_diary", "notify_skin_diary_chat"}:
            continue
        if status in {"submitted", "succeeded", "deduped"}:
            return True

    for task in ctx.runtime_tasks or []:
        if not isinstance(task, dict):
            continue
        task_type = str(task.get("task_type") or "").strip()
        status = str(task.get("status") or "").strip().lower()
        if task_type == "skin_diary_generation" and status in {
            "queued",
            "running",
            "wait_external",
            "succeeded",
        }:
            return True
        if task_type == "subagent_dispatch":
            payload = task.get("input_json")
            action_key = ""
            if isinstance(payload, dict):
                action_key = str(payload.get("action_key") or "").strip()
            if action_key == "skin_diary.handoff" and status in {
                "queued",
                "running",
                "wait_external",
                "succeeded",
            }:
                return True

    return False


def _deep_report_already_submitted(ctx: TurnContext) -> bool:
    for invocation in ctx.tool_invocations or []:
        if not isinstance(invocation, dict):
            continue
        tool_name = str(invocation.get("tool_name") or "").strip()
        status = str(invocation.get("status") or "").strip().lower()
        if tool_name not in {"deep_report_chat", "deep_research"}:
            continue
        if status in {"submitted", "succeeded", "deduped"}:
            return True

    for task in ctx.runtime_tasks or []:
        if not isinstance(task, dict):
            continue
        task_type = str(task.get("task_type") or "").strip()
        status = str(task.get("status") or "").strip().lower()
        if task_type == "deep_research" and status in {
            "queued",
            "running",
            "wait_external",
            "succeeded",
        }:
            return True
        if task_type == "subagent_dispatch":
            payload = task.get("input_json")
            if not isinstance(payload, dict):
                payload = task.get("payload") if isinstance(task.get("payload"), dict) else {}
            session_key = str(payload.get("session_key") or task.get("session_key") or "").strip()
            source = str(payload.get("source") or "").strip()
            action_key = str(payload.get("action_key") or "").strip()
            is_deep_report = (
                session_key.startswith("deep_report:")
                or source == "deep_report_chat"
                or action_key == "deep_report.handoff"
            )
            if is_deep_report and status in {
                "queued",
                "running",
                "wait_external",
                "succeeded",
            }:
                return True
    return False


def _build_evidence(ctx: TurnContext, item: dict[str, Any]) -> dict[str, Any]:
    raw = item.get("evidence")
    evidence: dict[str, Any]
    if isinstance(raw, dict):
        evidence = dict(raw)
    elif isinstance(raw, list):
        evidence = {"items": [str(v).strip() for v in raw if str(v).strip()]}
    elif raw:
        evidence = {"summary": str(raw).strip()}
    else:
        evidence = {}
    evidence.setdefault("user_message", ctx.user_message)
    evidence.setdefault("assistant_reply", ctx.assistant_reply)
    if ctx.first_token_reply:
        evidence.setdefault("first_token_reply", ctx.first_token_reply)
    if ctx.main_assistant_reply:
        evidence.setdefault("main_assistant_reply", ctx.main_assistant_reply)
    return evidence


def _build_payload(ctx: TurnContext, item: dict[str, Any]) -> dict[str, Any]:
    raw = item.get("payload")
    payload = dict(raw) if isinstance(raw, dict) else {}
    payload.setdefault("source", "cold_path")
    payload.setdefault("origin_session_key", ctx.session_key)
    action_type = str(item.get("action_type") or "").strip()
    if action_type == ACTION_GENERATE_DEEP_REPORT:
        payload.setdefault("user_query", _short_text(ctx.user_message, ctx.assistant_reply))
        return payload
    payload.setdefault("generation_input", {})
    generation_input = payload["generation_input"] if isinstance(payload["generation_input"], dict) else {}
    generation_input.setdefault("source", "mixed")
    generation_input.setdefault("regeneration_reason", "user_requested_after_image_analysis")
    if not generation_input.get("evidence"):
        generation_input["evidence"] = _short_text(ctx.user_message, ctx.assistant_reply)
    payload["generation_input"] = generation_input
    return payload


def _short_text(*parts: str) -> str:
    text = "；".join(" ".join(str(part or "").split()) for part in parts if str(part or "").strip())
    return text[:600]


def _dedupe_key(
    *,
    tenant_key: str,
    session_key: str,
    action_type: str,
    dependency_type: str,
    evidence: dict[str, Any],
) -> str:
    seed = json.dumps(
        {
            "tenant_key": tenant_key,
            "session_key": session_key,
            "action_type": action_type,
            "dependency_type": dependency_type,
            "user": str(evidence.get("user_message") or "")[:240],
            "assistant": str(evidence.get("assistant_reply") or "")[:240],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(seed.encode()).hexdigest()[:64]


_SUPPORTED_OBLIGATION_ACTIONS = {
    ACTION_GENERATE_SKIN_DIARY,
    ACTION_GENERATE_DEEP_REPORT,
}


async def _llm_complete_system_user(
    llm: LLMProvider,
    *,
    system: str,
    user: str,
    max_tokens: int,
    cache_tenant_key: str = "__default__",
) -> str:
    parts: list[str] = []
    async for chunk in llm.stream_with_retry(
        [
            {
                "role": "system",
                "content": system,
                "_cache_stable_prefix": system,
                "_cache_dynamic_tail": "",
                "_cache_tenant_key": cache_tenant_key,
                "_cache_lane": "cold_path_prefix_legacy",
            },
            {"role": "user", "content": user},
        ],
        max_tokens=max_tokens,
        temperature=0.0,
    ):
        if isinstance(chunk, TextChunk):
            parts.append(chunk.token)
    return "".join(parts).strip()


async def _llm_complete_cold_path_session(
    llm: LLMProvider,
    *,
    cache_repo: Any,
    system: str,
    user: str,
    prompt_fingerprint: str,
    tenant_key: str,
    session_key: str,
    max_tokens: int,
    window_turns: int,
) -> str:
    """Collect cold_path output using a short Responses session-cache window."""
    config = getattr(llm, "config", None)
    model = str(getattr(config, "model", "") or "unknown")
    thinking_type = _thinking_type(config)
    record = await cache_repo.get_session_cache(
        provider="volcengine",
        lane="cold_path",
        tenant_key=tenant_key,
        session_key=session_key,
        model=model,
        thinking_type=thinking_type,
        cache_mode="session_window",
        prompt_fingerprint=prompt_fingerprint,
        context_version=0,
    )
    cache_hit = record is not None and record.turn_count < window_turns
    previous_response_id = record.response_id if cache_hit else None
    input_items = (
        [{"type": "message", "role": "user", "content": user}]
        if cache_hit
        else [
            {"type": "message", "role": "system", "content": system},
            {"type": "message", "role": "user", "content": user},
        ]
    )
    logger.info(
        "cold_path session start tenant={} session={} cache_hit={} turn_count={} input_items={} prev_resp={}",
        tenant_key,
        session_key,
        cache_hit,
        record.turn_count if record else 0,
        len(input_items),
        (previous_response_id or "")[:24],
    )

    complete_session = getattr(llm, "complete_session")
    response = await complete_session(
        input_items=input_items,
        previous_response_id=previous_response_id,
        max_tokens=max_tokens,
        temperature=0.0,
    )
    response_id = str(getattr(response, "response_id", "") or "")
    output_text = str(getattr(response, "output_text", "") or "").strip()
    if not response_id:
        raise RuntimeError("cold_path session response returned no response_id")

    base_response_id = (record.base_response_id or record.response_id) if cache_hit and record else response_id
    turn_count = (record.turn_count if cache_hit and record else 0) + 1
    await cache_repo.upsert_session_cache(
        provider="volcengine",
        lane="cold_path",
        tenant_key=tenant_key,
        session_key=session_key,
        model=model,
        thinking_type=thinking_type,
        cache_mode="session_window",
        prompt_fingerprint=prompt_fingerprint,
        context_version=0,
        main_consolidated_from=0,
        context_fingerprint=_hash(user),
        response_id=response_id,
        base_response_id=base_response_id,
        turn_count=turn_count,
        expire_at=int(time.time()) + _CACHE_EXPIRE_S,
        metadata={
            "cache_hit": cache_hit,
            "window_turns": window_turns,
            "window_reset": bool(record and not cache_hit),
            "input_chars": len(user),
        },
    )
    logger.info(
        "cold_path session done tenant={} session={} cache_hit={} turn_count={} chars={} resp_id={}",
        tenant_key,
        session_key,
        cache_hit,
        turn_count,
        len(output_text),
        response_id[:24],
    )
    return output_text


def _hash(text: str) -> str:
    return hashlib.sha256(str(text or "").encode()).hexdigest()


def _thinking_type(config: Any) -> str:
    return "enabled" if bool(getattr(config, "thinking", False)) else "disabled"


def _parse_json_safe(raw: str) -> dict | None:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    start = raw.find("{")
    end = raw.rfind("}") + 1
    if start >= 0 and end > start:
        try:
            return json.loads(raw[start:end])
        except json.JSONDecodeError:
            pass
    return None
