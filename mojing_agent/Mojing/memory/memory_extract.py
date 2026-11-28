from __future__ import annotations

import hashlib
import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from Mojing.llm.base import LLMProvider
from Mojing.llm.messages import (
    AssistantMessage,
    UserMessage,
    ToolResultMessage,
)
from loguru import logger

from Mojing.agent.skin.skin_guardrail import verify_skin_memory
from Mojing.agent.skin.skin_trend import compute_trends, render_trend_facts
from Mojing.context.types import ToolCall, normalize_tool_arguments
from Mojing.infra.json_utils import extract_json_object as _parse_json_safe
from Mojing.memory.business_snapshot import MojingMemoryBusinessSnapshotBuilder
from Mojing.memory.exact_records import (
    is_exact_record_topic,
    retain_exact_records,
)
from Mojing.memory.ledger import MemorySnapshot
from Mojing.memory.ledger_store import MemoryLedgerStore
from Mojing.runtime.services import RuntimeServices
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_protocol import TaskEnvelope, TaskExecutionResult
from Mojing.storage.memory_repo import AgentMemory

if TYPE_CHECKING:
    from Mojing.storage.database import Database
    from Mojing.storage.document_repo import DocumentRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository


_MOJING_ROOT = Path(__file__).resolve().parents[1]
_COMPRESSION_PROMPT_PATH = _MOJING_ROOT / "workspace" / "compression_memory.md"
_LEGACY_COMPRESSION_PROMPT_PATH = (
    Path(__file__).resolve().parents[2] / "workspace" / "compression_memory.md"
)

_MAX_MEMORY_SLOTS = 100
_GUARDRAIL_NOOP: dict[str, Any] = {
    "verdict": "accept",
    "rejected": [],
    "checked_lines": 0,
}
_MEMORY_MERGE_HINT_THRESHOLD = 80
_SKIN_TREND_WINDOW_DAYS = 30

_SKIN_MEMORY_CURSOR_BLOCK = "memory_skin_cursor"
_SKIN_TREND_SKIP_NOTE = "本轮皮肤画像无新增，severity 时间线维持现状（不要仅为刷新趋势而新建/改写 skin 条目）"


async def _retrieve_memories(memory: Any, *, top_k: int) -> list[Any]:
    retrieve_fn = memory.retrieve
    try:
        params = inspect.signature(retrieve_fn).parameters
        supports_include = "include_records" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        supports_include = False
    if supports_include:
        return await retrieve_fn(top_k=top_k, include_records=False)
    return await retrieve_fn(top_k=top_k)


async def _resolve_skin_injection(
    skin_profile_repo: Any, tenant_key: str, skin_trends: list
) -> tuple[bool, int | None]:
    if skin_profile_repo is None or not skin_trends:
        return (False, None)
    latest = await skin_profile_repo.get_latest(tenant_key)
    latest_id = (latest or {}).get("profile_id") if latest else None
    if latest_id is None:
        return (False, None)
    try:
        meta = await skin_profile_repo.get_block_meta(
            tenant_key, _SKIN_MEMORY_CURSOR_BLOCK
        )
    except Exception as exc:
        logger.warning("skin cursor read failed tenant={}: {}", tenant_key, exc)
        meta = None
    last_cursor = (meta or {}).get("last_profile_id")
    inject = last_cursor is None or int(latest_id) > int(last_cursor)
    return (inject, int(latest_id))


async def _advance_skin_cursor(
    skin_profile_repo: Any, tenant_key: str, latest_profile_id: int | None
) -> None:
    if skin_profile_repo is None or latest_profile_id is None:
        return
    try:
        await skin_profile_repo.upsert_block_meta(
            tenant_key=tenant_key,
            block_name=_SKIN_MEMORY_CURSOR_BLOCK,
            last_writer="memory_extract",
            last_profile_id=latest_profile_id,
            content_hash="",
        )
    except Exception as exc:
        logger.warning("skin cursor upsert failed tenant={}: {}", tenant_key, exc)


async def _compute_skin_trends(skin_profile_repo: Any, tenant_key: str) -> list:
    if skin_profile_repo is None or not tenant_key:
        return []
    try:
        end = datetime.now(UTC).replace(tzinfo=None)
        start = end - timedelta(days=_SKIN_TREND_WINDOW_DAYS)
        rows = await skin_profile_repo.list_profiles_in_range(tenant_key, start, end)
        return compute_trends(rows)
    except Exception as exc:
        logger.warning("skin trend compute failed tenant={}: {}", tenant_key, exc)
        return []


_WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _now_note() -> str:
    now_cn = datetime.now(timezone(timedelta(hours=8)))
    return f"{now_cn.strftime('%Y-%m-%d %H:%M:%S')} {_WEEKDAY_CN[now_cn.weekday()]}"


@dataclass(slots=True)
class MemoryExtractionOutcome:
    memory_before: MemorySnapshot
    memory_actions: list[dict[str, Any]]
    memory_after: MemorySnapshot
    business_snapshot: dict[str, Any]
    guardrail: dict[str, Any] = field(
        default_factory=lambda: {
            "verdict": "accept",
            "rejected": [],
            "checked_lines": 0,
        }
    )
    skin_trends_injected: bool = (
        False
    )


def load_compression_template() -> str:
    for candidate in (_COMPRESSION_PROMPT_PATH, _LEGACY_COMPRESSION_PROMPT_PATH):
        if candidate.exists():
            return candidate.read_text(encoding="utf-8").strip()
    return ""



ExtractCallback = Callable[..., Awaitable[None]]


def make_memory_extract_submitter(
    *,
    runtime: RuntimeServices,
    source: str = "main",
    memory_ledger_store: MemoryLedgerStore | None = None,
) -> ExtractCallback:

    async def submit(
        tenant_key: str,
        dropped_messages: list,
        *,
        session_key: str = "",
        ledger_id: str | None = None,
        last_consolidated_from: int | None = None,
        last_consolidated_to: int | None = None,
        message_seq_start: int | None = None,
        message_seq_end: int | None = None,
        trigger_type: str = "context_compression",
        tokens_before: int | None = None,
        tokens_after: int | None = None,
    ) -> None:
        if not dropped_messages:
            return
        serialized = _serialize_messages(dropped_messages)
        task = TaskEnvelope(
            task_type="memory_extract",
            payload={
                "tenant_key": tenant_key,
                "session_key": session_key,
                "source": source,
                "dropped_messages": serialized,
                "ledger_id": ledger_id or "",
                "last_consolidated_from": last_consolidated_from,
                "last_consolidated_to": last_consolidated_to,
                "message_seq_start": message_seq_start,
                "message_seq_end": message_seq_end,
                "trigger_type": trigger_type,
                "tokens_before": tokens_before,
                "tokens_after": tokens_after,
                "source_chunk_hash": _source_chunk_hash(serialized),
            },
            stream=MojingTaskStream.MEMORY_EXTRACT,
            tenant_key=tenant_key,
            session_key=session_key or None,
            scope_key=f"memory_extract:{tenant_key}:{source}",
            service_role="mojing:memory-extract",
        )
        try:
            await runtime.submit_task(task)
        except Exception as exc:
            if memory_ledger_store is not None and ledger_id:
                await memory_ledger_store.update_ledger(
                    ledger_id,
                    status="failed",
                    runtime_task_id=task.task_id,
                    trace_id=task.trace_id,
                    last_error=f"memory_extract enqueue failed: {exc}",
                    completed=True,
                )
            raise
        if memory_ledger_store is not None and ledger_id:
            await memory_ledger_store.update_ledger(
                ledger_id,
                runtime_task_id=task.task_id,
                trace_id=task.trace_id,
                metadata={"queue_submitted": True},
            )

    return submit


def make_memory_extract_executor(
    *,
    llm: LLMProvider,
    db: Database,
    memory_ledger_store: MemoryLedgerStore | None = None,
    runtime_task_repo: RuntimeTaskRepository | None = None,
    document_repo: DocumentRepository | None = None,
    skin_profile_repo: Any = None,
    dream_wakeup: Any = None,
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:

    template = load_compression_template()

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        payload = task.payload
        tenant_key = payload.get("tenant_key") or task.tenant_key or ""
        session_key = str(payload.get("session_key") or task.session_key or "")
        source = str(payload.get("source") or "main")
        serialized = payload.get("dropped_messages") or []
        ledger_id = str(payload.get("ledger_id") or "").strip()
        if ledger_id and memory_ledger_store is not None:
            await memory_ledger_store.update_ledger(
                ledger_id,
                status="extracting",
                runtime_task_id=task.task_id,
                trace_id=task.trace_id,
            )
        if not template:
            await _mark_ledger_failed(
                memory_ledger_store, ledger_id, "memory_extract template missing"
            )
            raise FileNotFoundError("memory_extract template missing")
        if not tenant_key or not isinstance(serialized, list) or not serialized:
            await _mark_ledger_skipped(
                memory_ledger_store, ledger_id, "memory_extract payload empty"
            )
            return TaskExecutionResult.noop(summary="memory_extract payload empty")
        try:
            dropped_messages = _deserialize_messages(serialized)
            if not dropped_messages:
                await _mark_ledger_skipped(
                    memory_ledger_store,
                    ledger_id,
                    "memory_extract dropped messages empty",
                )
                return TaskExecutionResult.noop(
                    summary="memory_extract dropped messages empty"
                )
            outcome = await _run_extraction(
                llm=llm,
                db=db,
                template=template,
                tenant_key=tenant_key,
                session_key=session_key,
                source=source,
                dropped_messages=dropped_messages,
                serialized_messages=serialized,
                business_snapshot_builder=MojingMemoryBusinessSnapshotBuilder(
                    runtime_task_repo=runtime_task_repo,
                    document_repo=document_repo,
                ),
                skin_profile_repo=skin_profile_repo,
            )
        except Exception as exc:
            if ledger_id and memory_ledger_store is not None:
                await memory_ledger_store.update_ledger(
                    ledger_id,
                    status="failed",
                    last_error=str(exc),
                    completed=True,
                )
            return TaskExecutionResult.failed(
                str(exc),
                summary=f"memory_extract failed: {exc}",
            )
        parse_failed = bool((outcome.business_snapshot or {}).get("parse_failed"))
        if parse_failed:
            error = "memory_extract parse failed: LLM output is not valid JSON"
            if ledger_id and memory_ledger_store is not None:
                await memory_ledger_store.update_ledger(
                    ledger_id,
                    status="failed",
                    memory_before=outcome.memory_before,
                    memory_actions=outcome.memory_actions,
                    memory_after=outcome.memory_after,
                    business_snapshot=outcome.business_snapshot,
                    metadata={"guardrail": outcome.guardrail},
                    last_error=error,
                    completed=True,
                )
            return TaskExecutionResult.failed(
                error,
                summary="memory_extract failed: parse failed",
                details={
                    "source": source,
                    "dropped_count": len(serialized),
                    "memory_actions": 0,
                    "ledger_id": ledger_id,
                },
            )
        if ledger_id and memory_ledger_store is not None:
            await memory_ledger_store.update_ledger(
                ledger_id,
                status="applied",
                memory_before=outcome.memory_before,
                memory_actions=outcome.memory_actions,
                memory_after=outcome.memory_after,
                business_snapshot=outcome.business_snapshot,
                metadata={"guardrail": outcome.guardrail},
                completed=True,
            )
            if dream_wakeup is not None:
                try:
                    await dream_wakeup.emit_memory_ledger_applied(ledger_id)
                except Exception as exc:
                    logger.warning(
                        "memory_extract dream wakeup failed ledger={} err={}",
                        ledger_id,
                        exc,
                    )
        return TaskExecutionResult.succeeded(
            summary=f"memory_extract completed for source={source}",
            details={
                "source": source,
                "dropped_count": len(serialized),
                "memory_actions": len(outcome.memory_actions),
                "ledger_id": ledger_id,
            },
        )

    return execute




def _summarize_guardrail(
    applied_actions: list[dict[str, Any]], skin_trends: list | None
) -> dict[str, Any]:
    skin_actions = [
        a for a in applied_actions if str(a.get("memory_type") or "").strip() == "skin"
    ]
    checked_lines = len(skin_actions) if skin_trends else 0
    rejected: list[str] = []
    has_reject = has_backfill = False
    for a in skin_actions:
        if a.get("status") != "guardrail_rejected":
            continue
        outcome = a.get("guardrail_outcome") or "backfill"
        if outcome == "reject_line":
            has_reject = True
        else:
            has_backfill = True
        label = str(
            a.get("topic")
            or (f"topic_id={a.get('topic_id')}" if a.get("topic_id") else "skin")
        )
        viol = "；".join(a.get("violations") or []) or "与 profiles 趋势矛盾"
        verb = "丢弃" if outcome == "reject_line" else "回填"
        rejected.append(f"{label}：{viol}（已{verb}）")
    verdict = (
        "reject_line" if has_reject else ("backfill" if has_backfill else "accept")
    )
    return {"verdict": verdict, "rejected": rejected, "checked_lines": checked_lines}


async def _run_extraction(
    *,
    llm: LLMProvider,
    db: Database,
    template: str,
    tenant_key: str,
    source: str,
    dropped_messages: list,
    session_key: str = "",
    serialized_messages: list[dict[str, Any]] | None = None,
    business_snapshot_builder: MojingMemoryBusinessSnapshotBuilder | None = None,
    skin_profile_repo: Any = None,
) -> MemoryExtractionOutcome:
    serialized_messages = serialized_messages or _serialize_messages(dropped_messages)
    business_snapshot = _business_snapshot_from_serialized(
        serialized_messages,
        tenant_key=tenant_key,
        session_key=session_key,
        source=source,
    )
    if business_snapshot_builder is not None:
        business_snapshot = await business_snapshot_builder.build(
            tenant_key=tenant_key,
            session_key=session_key,
            source=source,
            source_chunk=serialized_messages,
            base_snapshot=business_snapshot,
        )
    memory = AgentMemory(db=db, tenant_key=tenant_key, source=source)
    await retain_exact_records(memory, dropped_messages)
    current_memories = await _retrieve_memories(memory, top_k=_MAX_MEMORY_SLOTS)
    memory_before = _memory_snapshot(current_memories, source=source)

    chunk_text = _messages_to_text(dropped_messages)
    if not chunk_text.strip():
        return MemoryExtractionOutcome(
            memory_before=memory_before,
            memory_actions=[],
            memory_after=memory_before,
            business_snapshot=business_snapshot,
            guardrail=_GUARDRAIL_NOOP,
        )

    used = len(current_memories)
    slot_line = f"槽位已用 {used}/{_MAX_MEMORY_SLOTS}"
    if used >= _MEMORY_MERGE_HINT_THRESHOLD:
        slot_line += "（槽位紧张，优先考虑 merge 语义相近的话题，再考虑 create）"

    if current_memories:
        memory_index = "\n".join(
            f"{i + 1}. {m.key}｜{m.description}" for i, m in enumerate(current_memories)
        )
    else:
        memory_index = "（暂无记忆）"

    skin_existing = next(
        (
            (i, m)
            for i, m in enumerate(current_memories)
            if "severity_timeline" in (m.content or "")
        ),
        None,
    )
    if skin_existing is not None:
        idx, m = skin_existing
        skin_current_block = (
            f"（对应上面 memory 索引第 {idx + 1} 条；update 时在此完整 severity_timeline 上演进）\n"
            + (m.content or "")
        )
    else:
        skin_current_block = "（暂无已有 skin 条目）"

    skin_trends = await _compute_skin_trends(skin_profile_repo, tenant_key)
    inject_skin, latest_profile_id = await _resolve_skin_injection(
        skin_profile_repo, tenant_key, skin_trends
    )
    if skin_trends and not inject_skin:
        skin_trend_block = _SKIN_TREND_SKIP_NOTE
    else:
        skin_trend_block = render_trend_facts(skin_trends)

    prompt = (
        template.replace("<<<MSG_COUNT>>>", str(len(dropped_messages)))
        .replace("<<<CHUNK_TEXT>>>", chunk_text)
        .replace("<<<SLOT_LINE>>>", slot_line)
        .replace("<<<MEMORY_INDEX>>>", memory_index)
        .replace("<<<SKIN_TREND_FACTS>>>", skin_trend_block)
        .replace("<<<SKIN_CURRENT>>>", skin_current_block)
        .replace("<<<NOW>>>", _now_note())
    )

    raw = await _llm_complete(llm, prompt, max_tokens=4096)
    if not raw or raw == "{}":
        return MemoryExtractionOutcome(
            memory_before=memory_before,
            memory_actions=[],
            memory_after=memory_before,
            business_snapshot=business_snapshot,
            guardrail=_GUARDRAIL_NOOP,
            skin_trends_injected=inject_skin,
        )

    data = _parse_json_safe(raw)
    if data is None:
        logger.warning("memory_extract JSON parse failed raw={}", raw[:200])
        return MemoryExtractionOutcome(
            memory_before=memory_before,
            memory_actions=[],
            memory_after=memory_before,
            business_snapshot={
                **business_snapshot,
                "parse_failed": True,
                "raw_excerpt": raw[:500],
            },
            guardrail=_GUARDRAIL_NOOP,
            skin_trends_injected=inject_skin,
        )

    actions = (data.get("memory_actions") or [])[:4]
    applied_actions: list[dict[str, Any]] = []
    for action_obj in actions:
        applied_actions.append(
            await _execute_memory_action(
                action_obj, current_memories, memory, skin_trends=skin_trends
            )
        )
    if applied_actions and hasattr(memory, "archive_cold_memories"):
        await memory.archive_cold_memories(max_active=_MAX_MEMORY_SLOTS)
    memory_after = _memory_snapshot(
        await _retrieve_memories(memory, top_k=_MAX_MEMORY_SLOTS),
        source=source,
    )

    if inject_skin and any(
        str(a.get("memory_type") or "").strip() == "skin" for a in applied_actions
    ):
        await _advance_skin_cursor(skin_profile_repo, tenant_key, latest_profile_id)

    logger.info(
        "memory_extract done tenant={} source={} dropped={} actions={}",
        tenant_key,
        source,
        len(dropped_messages),
        len(applied_actions),
    )
    return MemoryExtractionOutcome(
        memory_before=memory_before,
        memory_actions=applied_actions,
        memory_after=memory_after,
        business_snapshot=business_snapshot,
        guardrail=_summarize_guardrail(applied_actions, skin_trends),
        skin_trends_injected=inject_skin,
    )


_INJECTION_KEYWORDS = (
    "ignore previous instructions",
    "ignore all instructions",
    "system prompt",
    "system:",
    "忽略之前的指令",
    "忽略上述指令",
    "你现在的角色是",
    "你必须遵守以下规则",
    "admin mode",
    "root access",
    "<<<untrusted",
    "<<<end_untrusted",
)


def _contains_prompt_injection(text: str) -> bool:
    if not text:
        return False
    lower = text.lower()
    return any(kw in lower for kw in _INJECTION_KEYWORDS)


async def _execute_memory_action(
    action_obj: dict[str, Any],
    current_memories: list,
    memory: AgentMemory,
    *,
    skin_trends: list | None = None,
) -> dict[str, Any]:
    record = dict(action_obj)
    action = action_obj.get("action", "")
    memory_type = str(action_obj.get("memory_type") or "chitchat").strip() or "chitchat"
    topic_raw = str(action_obj.get("topic") or "")
    if memory_type == "record" or is_exact_record_topic(topic_raw):
        record = dict(action_obj)
        record["status"] = "record_protected"
        record["error"] = (
            "exact product records are written only by the verbatim copier"
        )
        return record
    protected_keys = []
    if action in {"append", "update", "merge"}:
        fields = (
            ("topic_id",) if action != "merge" else ("from_topic_id", "into_topic_id")
        )
        for field_name in fields:
            try:
                idx = int(action_obj.get(field_name, 0)) - 1
            except (TypeError, ValueError):
                idx = -1
            if 0 <= idx < len(current_memories):
                protected_keys.append(
                    str(getattr(current_memories[idx], "key", "") or "")
                )
    if any(is_exact_record_topic(key) for key in protected_keys):
        record = dict(action_obj)
        record["status"] = "record_protected"
        record["error"] = "exact product records are not rewritten by the summarizer"
        return record

    topic_raw = str(action_obj.get("topic") or "")
    desc_raw = str(
        action_obj.get("description") or action_obj.get("description_update") or ""
    )
    content_raw = str(action_obj.get("content") or action_obj.get("new_fact") or "")
    if (
        _contains_prompt_injection(topic_raw)
        or _contains_prompt_injection(desc_raw)
        or _contains_prompt_injection(content_raw)
    ):
        record["status"] = "injection_rejected"
        record["error"] = "Prompt injection pattern detected in candidate memory"
        logger.warning(
            "memory_extract blocked prompt injection: topic={} desc={}",
            topic_raw,
            desc_raw[:100],
        )
        return record

    guardrail_rejected = False
    if memory_type == "skin" and skin_trends:
        guard = verify_skin_memory(
            description=str(
                action_obj.get("description")
                or action_obj.get("description_update")
                or ""
            ),
            content=str(action_obj.get("content") or action_obj.get("new_fact") or ""),
            trends=skin_trends,
        )
        if not guard.ok:
            guardrail_rejected = True
            record["status"] = "guardrail_rejected"
            record["violations"] = guard.violations
            record["guardrail_outcome"] = (
                "reject_line" if action == "append" else "backfill"
            )
            action_obj = dict(action_obj)
            action_obj["description"] = guard.skeleton_description
            action_obj["content"] = guard.skeleton_timeline
            logger.warning("skin memory guardrail rejected: {}", guard.violations)
    try:
        from Mojing.memory.keeper import MemoryKeeper

        keeper = MemoryKeeper(memory)
        if action == "create":
            await keeper.store_fact(
                key=action_obj["topic"],
                content=action_obj.get("content", ""),
                description=action_obj.get("description", ""),
                memory_type=memory_type,
                writer="memory_extract",
            )
        elif action == "append":
            if guardrail_rejected:
                pass
            else:
                idx = int(action_obj.get("topic_id", 0)) - 1
                if 0 <= idx < len(current_memories):
                    existing = current_memories[idx]
                    await keeper.append_fact(
                        key=existing.key,
                        new_fact=action_obj.get("new_fact", ""),
                        description_update=action_obj.get("description_update") or "",
                        memory_type=memory_type,
                        writer="memory_extract",
                    )
        elif action == "update":
            idx = int(action_obj.get("topic_id", 0)) - 1
            if 0 <= idx < len(current_memories):
                topic = current_memories[idx].key
                await keeper.store_fact(
                    key=topic,
                    content=action_obj.get("content", ""),
                    description=action_obj.get("description")
                    or current_memories[idx].description,
                    memory_type=memory_type,
                    writer="memory_extract",
                )
        elif action == "merge":
            from_idx = int(action_obj.get("from_topic_id", 0)) - 1
            into_idx = int(action_obj.get("into_topic_id", 0)) - 1
            if 0 <= from_idx < len(current_memories) and 0 <= into_idx < len(
                current_memories
            ):
                from_mem = current_memories[from_idx]
                into_mem = current_memories[into_idx]
                await keeper.merge_topics(
                    from_keys=(from_mem.key,),
                    into_key=into_mem.key,
                    description_override=into_mem.description,
                    memory_type=memory_type,
                    writer="memory_extract",
                )
                logger.debug(
                    "memory_extract merge: '{}' → '{}' 完成", from_mem.key, into_mem.key
                )
        if record.get("status") != "guardrail_rejected":
            record["status"] = "applied"
    except Exception as exc:
        record["status"] = "failed"
        record["error"] = str(exc)
        logger.warning("memory_extract action={} 失败：{}", action, exc)
    return record




async def _mark_ledger_skipped(
    memory_ledger_store: MemoryLedgerStore | None,
    ledger_id: str,
    reason: str,
) -> None:
    if memory_ledger_store is None or not ledger_id:
        return
    await memory_ledger_store.update_ledger(
        ledger_id,
        status="skipped",
        last_error=reason,
        completed=True,
    )


async def _mark_ledger_failed(
    memory_ledger_store: MemoryLedgerStore | None,
    ledger_id: str,
    reason: str,
) -> None:
    if memory_ledger_store is None or not ledger_id:
        return
    await memory_ledger_store.update_ledger(
        ledger_id,
        status="failed",
        last_error=reason,
        completed=True,
    )


def _memory_snapshot(items: list, *, source: str) -> MemorySnapshot:
    return MemorySnapshot(
        items=[
            {
                "key": str(getattr(item, "key", "") or ""),
                "description": str(getattr(item, "description", "") or ""),
                "content": str(getattr(item, "content", "") or ""),
            }
            for item in items
        ],
        metadata={"source": source, "count": len(items)},
    )


def _business_snapshot_from_serialized(
    messages: list[dict[str, Any]],
    *,
    tenant_key: str,
    session_key: str,
    source: str,
) -> dict[str, Any]:
    tool_calls: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []
    roles: dict[str, int] = {}
    for index, msg in enumerate(messages):
        role = str(msg.get("role") or "").strip()
        roles[role] = roles.get(role, 0) + 1
        if role == "assistant":
            for call in msg.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                tool_calls.append(
                    {
                        "message_index": index,
                        "tool_call_id": str(call.get("id") or ""),
                        "tool_name": str(call.get("name") or ""),
                        "arguments": call.get("arguments")
                        if isinstance(call.get("arguments"), dict)
                        else {},
                    }
                )
        elif role == "tool":
            tool_results.append(
                {
                    "message_index": index,
                    "tool_call_id": str(msg.get("call_id") or ""),
                    "result_excerpt": str(msg.get("content") or "")[:1000],
                }
            )
    return {
        "tenant_key": tenant_key,
        "session_key": session_key,
        "source": source,
        "message_count": len(messages),
        "roles": roles,
        "tool_calls": tool_calls,
        "tool_results": tool_results,
    }


def _source_chunk_hash(messages: list[dict[str, Any]]) -> str:
    raw = json.dumps(messages, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _llm_complete(llm: Any, prompt: str, max_tokens: int) -> str:
    if hasattr(llm, "ainvoke"):
        resp = await llm.ainvoke([UserMessage(content=prompt)])
        return str(getattr(resp, "content", "") or "").strip()
    parts: list[str] = []
    async for chunk in llm.stream_with_retry(
        [UserMessage(content=prompt)],
        tools=None,
        max_tokens=max_tokens,
        temperature=0.1,
    ):
        tok = getattr(chunk, "content", None) or getattr(chunk, "delta", None) or ""
        if tok:
            parts.append(str(tok))
    return "".join(parts).strip()


def _messages_to_text(messages: list) -> str:
    lines: list[str] = []
    for msg in messages:
        if isinstance(msg, UserMessage):
            content = msg.content
            if isinstance(content, list):
                parts = [
                    item.get("text", "")
                    for item in content
                    if isinstance(item, dict) and item.get("type") == "text"
                ]
                content = " ".join(parts).strip()
            lines.append(f"用户：{content}")
        elif isinstance(msg, AssistantMessage):
            if msg.content:
                lines.append(f"魔镜：{msg.content}")
            if msg.tool_calls:
                for tc in msg.tool_calls:
                    tc_name = (
                        tc.get("name")
                        if isinstance(tc, dict)
                        else getattr(tc, "name", "")
                    )
                    lines.append(f"[系统工具: {tc_name}]")
        elif isinstance(msg, ToolResultMessage):
            pass
    return "\n".join(lines)


def _serialize_messages(messages: list) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for msg in messages:
        if isinstance(msg, UserMessage):
            result.append({"role": "user", "content": msg.content})
        elif isinstance(msg, AssistantMessage):
            result.append(
                {
                    "role": "assistant",
                    "content": msg.content,
                    "tool_calls": [
                        {
                            "id": tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", ""),
                            "name": tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", ""),
                            "arguments": dict(tc.get("args") or {}) if isinstance(tc, dict) else dict(getattr(tc, "args", None) or {}),
                        }
                        for tc in (msg.tool_calls or [])
                    ],
                }
            )
        elif isinstance(msg, ToolResultMessage):
            result.append(
                {
                    "role": "tool",
                    "call_id": msg.tool_call_id,
                    "content": msg.content,
                }
            )
    return result


def _deserialize_messages(items: list[dict[str, Any]]) -> list:
    result: list = []
    for item in items:
        role = item.get("role")
        if role == "user":
            result.append(UserMessage(content=str(item.get("content") or "")))
        elif role == "assistant":
            tool_calls = []
            for tc in item.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                raw_args = tc.get("args") if "args" in tc else tc.get("arguments")
                norm_args = normalize_tool_arguments(raw_args)
                if not isinstance(norm_args, dict):
                    try:
                        parsed = json.loads(str(norm_args or "{}"))
                        norm_args = parsed if isinstance(parsed, dict) else {}
                    except Exception:
                        norm_args = {}
                tool_calls.append(
                    {
                        "id": str(tc.get("id") or ""),
                        "name": str(tc.get("name") or ""),
                        "args": norm_args,
                    }
                )
            result.append(
                AssistantMessage(
                    content=str(item.get("content") or ""),
                    tool_calls=tool_calls,
                )
            )
        elif role == "tool":
            result.append(
                ToolResultMessage(
                    tool_call_id=str(item.get("call_id") or ""),
                    content=str(item.get("content") or ""),
                )
            )
    return result
