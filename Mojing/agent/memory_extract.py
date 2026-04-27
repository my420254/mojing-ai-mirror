"""从被压缩丢弃的消息中提取长期记忆。

以前这段逻辑混在 ColdPathHook 里、由后台 worker 调用——worker 还要反过来
摸主 Agent 的内存 Loop，架构扭曲。现在拆开：

  - 压缩本身（找边界 + 推 consolidated_from）由主 Agent 同步触发
    → 见 SessionStore.maybe_compress()
  - 被丢弃消息的 LLM 提取现在走 durable task：
    SessionStore / SubagentStore 负责入队，worker 消费后调用本模块执行提取
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Awaitable, Callable, TYPE_CHECKING

from loguru import logger

from simpleclaw.core.messages import AssistantMessage, ToolCall, ToolResultMessage, UserMessage
from simpleclaw.llm.base import LLMProvider
from simpleclaw.llm.chunks import TextChunk
from simpleclaw.runtime.services import RuntimeServices
from simpleclaw.runtime.task_protocol import TaskEnvelope, TaskExecutionResult

from Mojing.runtime.streams import MojingTaskStream
from Mojing.storage.memory_repo import MySQLMemory

if TYPE_CHECKING:
    from Mojing.storage.database import Database


_COMPRESSION_PROMPT_PATH = Path(__file__).parent.parent / "workspace" / "compression_memory.md"

_MAX_MEMORY_SLOTS = 20
_MEMORY_MERGE_HINT_THRESHOLD = 15


def load_compression_template() -> str:
    if _COMPRESSION_PROMPT_PATH.exists():
        return _COMPRESSION_PROMPT_PATH.read_text(encoding="utf-8").strip()
    return ""


# ------------------------------------------------------------------
# 公共入口
# ------------------------------------------------------------------

ExtractCallback = Callable[[str, list], Awaitable[None]]


def make_memory_extractor(
    *,
    llm: LLMProvider,
    db: "Database",
    source: str = "main",
) -> ExtractCallback:
    """返回 legacy direct extractor 回调 (tenant_key, dropped_messages) -> None。

    生产路径使用 make_memory_extract_submitter() 入 durable task queue；
    这个 direct extractor 仅保留给未接 runtime 的调用方或本地调试。
    所有异常都被吞并记录日志，不抛给调用方。
    """
    template = load_compression_template()

    async def extract(tenant_key: str, dropped_messages: list) -> None:
        if not template or not dropped_messages:
            return
        try:
            await _run_extraction(
                llm=llm,
                db=db,
                template=template,
                tenant_key=tenant_key,
                source=source,
                dropped_messages=dropped_messages,
            )
        except Exception as exc:
            logger.warning(
                "memory_extract failed tenant={} source={}: {}",
                tenant_key, source, exc,
            )

    return extract


def make_memory_extract_submitter(
    *,
    runtime: RuntimeServices,
    source: str = "main",
) -> ExtractCallback:
    """返回一个 async 回调 (tenant_key, dropped_messages) -> None。

    新实现不再直接执行提取，而是把 memory_extract durable task 入队。
    """

    async def submit(tenant_key: str, dropped_messages: list) -> None:
        if not dropped_messages:
            return
        task = TaskEnvelope(
            task_type="memory_extract",
            payload={
                "tenant_key": tenant_key,
                "source": source,
                "dropped_messages": _serialize_messages(dropped_messages),
            },
            stream=MojingTaskStream.MEMORY_EXTRACT,
            tenant_key=tenant_key,
            scope_key=f"memory_extract:{tenant_key}:{source}",
            service_role="mojing:memory-extract",
        )
        await runtime.submit_task(task)

    return submit


def make_memory_extract_executor(
    *,
    llm: LLMProvider,
    db: "Database",
) -> Callable[[TaskEnvelope], Awaitable[TaskExecutionResult]]:
    """消费 memory_extract durable task。"""

    template = load_compression_template()

    async def execute(task: TaskEnvelope) -> TaskExecutionResult:
        payload = task.payload
        tenant_key = payload.get("tenant_key") or task.tenant_key or ""
        source = str(payload.get("source") or "main")
        serialized = payload.get("dropped_messages") or []
        if not template:
            return TaskExecutionResult.noop(summary="memory_extract template missing")
        if not tenant_key or not isinstance(serialized, list) or not serialized:
            return TaskExecutionResult.noop(summary="memory_extract payload empty")
        try:
            dropped_messages = _deserialize_messages(serialized)
            if not dropped_messages:
                return TaskExecutionResult.noop(summary="memory_extract dropped messages empty")
            await _run_extraction(
                llm=llm,
                db=db,
                template=template,
                tenant_key=tenant_key,
                source=source,
                dropped_messages=dropped_messages,
            )
        except Exception as exc:
            return TaskExecutionResult.failed(
                str(exc),
                summary=f"memory_extract failed: {exc}",
            )
        return TaskExecutionResult.succeeded(
            summary=f"memory_extract completed for source={source}",
            details={"source": source, "dropped_count": len(serialized)},
        )

    return execute


# ------------------------------------------------------------------
# 提取实现
# ------------------------------------------------------------------

async def _run_extraction(
    *,
    llm: LLMProvider,
    db: "Database",
    template: str,
    tenant_key: str,
    source: str,
    dropped_messages: list,
) -> None:
    chunk_text = _messages_to_text(dropped_messages)
    if not chunk_text.strip():
        return

    memory = MySQLMemory(db=db, tenant_key=tenant_key, source=source)
    current_memories = await memory.retrieve(top_k=_MAX_MEMORY_SLOTS)
    used = len(current_memories)
    slot_line = f"槽位已用 {used}/{_MAX_MEMORY_SLOTS}"
    if used >= _MEMORY_MERGE_HINT_THRESHOLD:
        slot_line += "（槽位紧张，优先考虑 merge 语义相近的话题，再考虑 create）"

    if current_memories:
        memory_index = "\n".join(
            f"{i + 1}. {m.key}｜{m.description}"
            for i, m in enumerate(current_memories)
        )
    else:
        memory_index = "（暂无记忆）"

    prompt = (
        template
        .replace("<<<MSG_COUNT>>>", str(len(dropped_messages)))
        .replace("<<<CHUNK_TEXT>>>", chunk_text)
        .replace("<<<SLOT_LINE>>>", slot_line)
        .replace("<<<MEMORY_INDEX>>>", memory_index)
    )

    raw = await _llm_complete(llm, prompt, max_tokens=1024)
    if not raw or raw == "{}":
        return

    data = _parse_json_safe(raw)
    if data is None:
        logger.warning("memory_extract JSON parse failed raw={}", raw[:200])
        return

    actions = (data.get("memory_actions") or [])[:4]
    for action_obj in actions:
        await _execute_memory_action(action_obj, current_memories, memory)

    logger.info(
        "memory_extract done tenant={} source={} dropped={} actions={}",
        tenant_key, source, len(dropped_messages), len(actions),
    )


async def _execute_memory_action(
    action_obj: dict[str, Any],
    current_memories: list,
    memory: MySQLMemory,
) -> None:
    """执行一条 memory_action（create / append / update / merge）。"""
    action = action_obj.get("action", "")
    try:
        if action == "create":
            await memory.store(
                key=action_obj["topic"],
                content=action_obj.get("content", ""),
                description=action_obj.get("description", ""),
            )
        elif action == "append":
            idx = int(action_obj.get("topic_id", 0)) - 1
            if 0 <= idx < len(current_memories):
                existing = current_memories[idx]
                new_fact = action_obj.get("new_fact", "")
                new_content = (
                    f"{existing.content}\n\n{new_fact}"
                    if existing.content else new_fact
                )
                new_desc = action_obj.get("description_update") or existing.description
                await memory.store(key=existing.key, content=new_content, description=new_desc)
        elif action == "update":
            idx = int(action_obj.get("topic_id", 0)) - 1
            if 0 <= idx < len(current_memories):
                topic = current_memories[idx].key
                await memory.store(
                    key=topic,
                    content=action_obj.get("content", ""),
                    description=action_obj.get("description") or current_memories[idx].description,
                )
        elif action == "merge":
            from_idx = int(action_obj.get("from_topic_id", 0)) - 1
            into_idx = int(action_obj.get("into_topic_id", 0)) - 1
            if 0 <= from_idx < len(current_memories) and 0 <= into_idx < len(current_memories):
                from_mem = current_memories[from_idx]
                into_mem = current_memories[into_idx]
                merged_content = (
                    f"{into_mem.content}\n\n{from_mem.content}"
                    if into_mem.content else from_mem.content
                )
                await memory.store(
                    key=into_mem.key,
                    content=merged_content,
                    description=into_mem.description,
                )
                await memory.delete(from_mem.key)
                logger.debug("memory_extract merge: '{}' → '{}' 完成", from_mem.key, into_mem.key)
    except Exception as exc:
        logger.warning("memory_extract action={} 失败：{}", action, exc)


# ------------------------------------------------------------------
# 辅助工具
# ------------------------------------------------------------------

async def _llm_complete(llm: LLMProvider, prompt: str, max_tokens: int) -> str:
    parts: list[str] = []
    async for chunk in llm.stream_with_retry(
        [{"role": "user", "content": prompt}],
        max_tokens=max_tokens,
        temperature=0.0,
    ):
        if isinstance(chunk, TextChunk):
            parts.append(chunk.token)
    return "".join(parts).strip()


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
            return None
    return None


def _messages_to_text(messages: list) -> str:
    """把内部 Message 对象拼成可读 chunk 文本，喂给 LLM。"""
    lines: list[str] = []
    for msg in messages:
        if isinstance(msg, UserMessage):
            lines.append(f"用户：{msg.content}")
        elif isinstance(msg, AssistantMessage):
            if msg.content:
                lines.append(f"魔镜：{msg.content}")
            if msg.tool_calls:
                for tc in msg.tool_calls:
                    lines.append(f"[工具调用 {tc.name}]")
        elif isinstance(msg, ToolResultMessage):
            text = msg.content if isinstance(msg.content, str) else str(msg.content)
            lines.append(f"[工具结果] {text[:200]}")
    return "\n".join(lines)


def _serialize_messages(messages: list) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for msg in messages:
        if isinstance(msg, UserMessage):
            result.append({"role": "user", "content": msg.content})
        elif isinstance(msg, AssistantMessage):
            result.append({
                "role": "assistant",
                "content": msg.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "name": tc.name,
                        "arguments": tc.arguments,
                    }
                    for tc in msg.tool_calls
                ],
            })
        elif isinstance(msg, ToolResultMessage):
            result.append({
                "role": "tool",
                "call_id": msg.call_id,
                "content": msg.content,
            })
    return result


def _deserialize_messages(items: list[dict[str, Any]]) -> list:
    result: list = []
    for item in items:
        role = item.get("role")
        if role == "user":
            result.append(UserMessage(content=str(item.get("content") or "")))
        elif role == "assistant":
            tool_calls = [
                ToolCall(
                    id=str(tc.get("id") or ""),
                    name=str(tc.get("name") or ""),
                    arguments=tc.get("arguments") or {},
                )
                for tc in (item.get("tool_calls") or [])
                if isinstance(tc, dict)
            ]
            result.append(AssistantMessage(
                content=str(item.get("content") or ""),
                tool_calls=tool_calls,
            ))
        elif role == "tool":
            result.append(ToolResultMessage(
                call_id=str(item.get("call_id") or ""),
                content=str(item.get("content") or ""),
            ))
    return result
