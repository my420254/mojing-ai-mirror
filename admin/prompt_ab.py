"""管理页提示词对比。

同一个进程里有两个主 Agent 实例。A 是启动时的正式实例，稳定提示词保持不动。
点「同时发送」时新建 B：B 自己读一遍提示词，再把正在测的那一段换成草稿，之后这份稳定提示词固定。
admin/routes.py 只接收页面请求并调用这里。对话和回合后的任务走原版主 Agent，按各自的用户 ID 分开。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

from simpleclaw.core.events import ErrorEvent, TextEvent

from Mojing.agent.shared.capabilities import AgentCapabilities

# file key -> (prompt_surface, journey stage)
COMPARE_TARGETS: dict[str, tuple[str, str]] = {
    "agent": ("app", "novice"),
    "soul": ("app", "novice"),
    "tool": ("app", "novice"),
    "compliance": ("app", "novice"),
    "novice": ("app", "novice"),
    "explore": ("app", "explore"),
    "device_agent": ("device", "novice"),
    "device_soul": ("device", "novice"),
    "device_tool": ("device", "novice"),
    "device_novice": ("device", "novice"),
    "device_explore": ("device", "explore"),
}

_RESTART_HINT = "草稿改过了，先点「重启草稿 Agent」，B 才会用这版提示词"


def require_two_users(user_a: str, user_b: str) -> tuple[str, str]:
    """A、B 各用一个用户 ID。可以是新起的字符串。两个必须都填，而且不能相同。"""
    left = user_a.strip()
    right = user_b.strip()
    if not left or not right:
        raise PromptAbError("先填两个用户 ID，可以新起")
    if left == right:
        raise PromptAbError("A 和 B 要用两个不同的用户 ID")
    return left, right


class PromptAbError(ValueError):
    """页面可以直接展示的对比错误。"""


class _DraftAgent:
    """记住这一次装好的 B：实例、正在测的文件、当时的磁盘原文和草稿。"""

    def __init__(self, agent: Any, file_key: str, disk: str, text_b: str) -> None:
        self.agent = agent
        self.file_key = file_key
        self.disk = disk
        self.text_b = text_b


_draft: _DraftAgent | None = None


def prepare_prompt_pair(
    *,
    file_key: str,
    disk_text: str,
    text_a: str,
    text_b: str,
    question: str,
) -> dict[str, str]:
    """校验这一轮对比。通过后返回两边共用的参数。"""
    loaded = _load_pair(file_key=file_key, disk_text=disk_text, text_a=text_a, text_b=text_b)
    asked = question.strip()
    if not asked:
        raise PromptAbError("先写一句要问的话")
    loaded["question"] = asked
    return loaded


def restart_draft_agent(
    official: Any,
    *,
    file_key: str,
    disk_text: str,
    text_a: str,
    text_b: str,
) -> None:
    """新建一个 B Agent，并在这一次启动时把草稿装进它自己的提示词。"""
    global _draft
    loaded = _load_pair(file_key=file_key, disk_text=disk_text, text_a=text_a, text_b=text_b)
    fresh = _new_agent_like(official)
    fresh._stable_cache = freeze_draft_cache(
        fresh._stable_cache,
        stage=loaded["stage"],
        surface=loaded["surface"],
        disk=loaded["disk"],
        text_b=loaded["text_b"],
    )
    _draft = _DraftAgent(fresh, file_key, loaded["disk"], loaded["text_b"])


def freeze_draft_cache(
    cache: dict[tuple[str, str], list[str]],
    *,
    stage: str,
    surface: str,
    disk: str,
    text_b: str,
) -> dict[tuple[str, str], list[str]]:
    """复制 B 启动时读到的提示词，并把正在测的那一段换成草稿。不改传入的缓存。"""
    source = cache.get((stage, surface))
    if source is None:
        raise PromptAbError("这个阶段的正式提示词还没装进 Agent")
    copied = {key: list(value) for key, value in cache.items()}
    copied[(stage, surface)] = _swap_section(source, disk, text_b)
    return copied


def _load_pair(*, file_key: str, disk_text: str, text_a: str, text_b: str) -> dict[str, str]:
    """确认这个文件能对比，并且左边文字就是磁盘上的正式版。"""
    target = COMPARE_TARGETS.get(file_key)
    if target is None:
        raise PromptAbError("这个文件不在主 Agent 的稳定提示词里，不能做左右对比")
    disk = disk_text.strip()
    if text_a.strip() != disk:
        raise PromptAbError("左侧正式版和磁盘不一致，请重新点开这个文件")
    if not disk:
        raise PromptAbError("这个文件是空的，主 Agent 不会把它放进提示词")
    surface, stage = target
    return {
        "surface": surface,
        "stage": stage,
        "disk": disk,
        "text_b": text_b,
    }


def _swap_section(sections: list[str], old: str, new: str) -> list[str]:
    """在 B 自己的提示词列表里，把和磁盘原文相同的第一段换成草稿。"""
    old_s = old.strip()
    new_s = new.strip()
    if not old_s:
        raise PromptAbError("这个文件是空的，主 Agent 不会把它放进提示词")
    replaced = False
    out: list[str] = []
    for section in sections:
        if not replaced and section.strip() == old_s:
            out.append(new_s)
            replaced = True
        else:
            out.append(section)
    if not replaced:
        raise PromptAbError("B 启动时读到的提示词和磁盘文件不一致，请先重启服务，再重启草稿 Agent")
    return out


def _new_agent_like(official: Any) -> Any:
    """按正式 Agent 的同一套依赖新建一个主 Agent。初始化时它会自己读提示词进自己的缓存。"""
    from Mojing.agent.main.main_agent import MainAgent

    return MainAgent(
        db=official._db,
        document_repo=official._document_repo,
        image_repo=official._image_repo,
        base_registry=official._base_registry,
        tool_factories=list(official._tool_factories),
        device_tool_factories=list(official._device_tool_factories),
        staged_tool_factories=list(official._staged_tool_factories),
        runtime_task_repo=official._runtime_task_repo,
        action_usage_repo=official._action_usage_repo,
        completion_event_repo=official._completion_event_repo,
        skincare_cabinet_repo=official._skincare_cabinet_repo,
        skin_profile_repo=official._skin_profile_repo,
        tenant_state_repo=official._tenant_state_repo,
        tool_invocation_store=official._tool_invocation_store,
    )


def _require_draft(file_key: str, disk: str, text_b: str) -> Any:
    """取出刚装好的 B。草稿或文件若已变化，要求先重新装，避免用旧实例回答。"""
    if (
        _draft is None
        or _draft.file_key != file_key
        or _draft.disk != disk
        or _draft.text_b != text_b
    ):
        raise PromptAbError(_RESTART_HINT)
    return _draft.agent


async def iter_prompt_pair(
    main_agent: Any,
    llm: Any,
    prepared: dict[str, str],
    *,
    file_key: str,
    user_a: str,
    user_b: str,
    sessions: Any,
    container: Any,
) -> AsyncIterator[dict[str, Any]]:
    """A、B 两个 Agent 同时开始，谁先出字就先把那一边的事件送出来。"""
    surface = prepared["surface"]
    stage = prepared["stage"]
    question = prepared["question"]
    draft_agent = _require_draft(file_key, prepared["disk"], prepared["text_b"])
    left, right = require_two_users(user_a, user_b)

    queue: asyncio.Queue[tuple[str, dict[str, Any] | None]] = asyncio.Queue()
    started = time.perf_counter()

    async def pump(arm: str, agent: Any, tenant: str) -> None:
        try:
            async for event in _iter_arm(
                agent,
                llm,
                sessions,
                container,
                tenant=tenant,
                surface=surface,
                stage=stage,
                question=question,
                started=started,
            ):
                await queue.put((arm, event))
        except PromptAbError as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            await queue.put((arm, {"type": "error", "error": str(exc), "elapsed_ms": elapsed}))
        except Exception as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            await queue.put((arm, {"type": "error", "error": str(exc), "elapsed_ms": elapsed}))
        finally:
            await queue.put((arm, None))

    tasks = (
        asyncio.create_task(pump("a", main_agent, left)),
        asyncio.create_task(pump("b", draft_agent, right)),
    )
    ended = 0
    while ended < len(tasks):
        arm, event = await queue.get()
        if event is None:
            ended += 1
            continue
        event["arm"] = arm
        yield event
    await asyncio.gather(*tasks)


async def _iter_arm(
    agent: Any,
    llm: Any,
    sessions: Any,
    container: Any,
    *,
    tenant: str,
    surface: str,
    stage: str,
    question: str,
    started: float,
) -> AsyncIterator[dict[str, Any]]:
    """跑一边的一轮。稳定提示词用这一边实例自己的缓存，档案和记录用这个用户 ID。"""
    from Mojing.api.request_utils import normalize_session_key
    from Mojing.runtime.post_turn import build_recent_qa_context, enqueue_post_turn_tasks
    from Mojing.runtime.turn_facts import collect_turn_facts

    del llm
    capabilities = AgentCapabilities(prompt_surface=surface)
    session_key = normalize_session_key("", tenant)
    lock = sessions.get_lock(session_key)
    async with lock:
        loop = await sessions.get_or_create(
            session_key,
            tenant,
            capabilities=capabilities,
        )
        await sessions.maybe_compress(session_key, tenant)
        loop.context_builder = await agent.make_context_builder(tenant, stage, capabilities)
        loop.tool_registry = agent.make_tool_registry(tenant, stage, capabilities)
        sessions.set_turn_context(
            session_key,
            tenant_key=tenant,
            query=question,
            capture_photo_enabled=capabilities.capture_photo_enabled,
        )
        messages_before = loop.absolute_message_count
        turn_started_ms = int(time.time() * 1000)
        parts: list[str] = []
        first: int | None = None
        async for event in loop.run(question):
            elapsed = int((time.perf_counter() - started) * 1000)
            if isinstance(event, TextEvent):
                if first is None:
                    first = elapsed
                parts.append(event.token)
                yield {"type": "chunk", "text": event.token, "elapsed_ms": elapsed, "ttft_ms": first}
            elif isinstance(event, ErrorEvent):
                raise PromptAbError(event.message)
        saved = await sessions.save_turn(session_key, tenant, messages_before)
        if not saved:
            raise PromptAbError("这轮对话没有写进该用户的会话记录")
        reply = "".join(parts).strip()
        if reply and getattr(container, "runtime", None) is not None:
            recent_messages = loop.messages_since_absolute(messages_before)
            prior_end = loop.local_index_for_absolute(messages_before)
            turn_facts = await collect_turn_facts(
                container,
                tenant_key=tenant,
                session_key=session_key,
                since_ms=turn_started_ms,
                messages=recent_messages,
            )
            await enqueue_post_turn_tasks(
                container,
                tenant_key=tenant,
                session_key=session_key,
                user_message=question,
                assistant_reply=reply,
                main_assistant_reply=reply,
                recent_qa=build_recent_qa_context(loop.messages[:prior_end]),
                **turn_facts,
            )
    total = int((time.perf_counter() - started) * 1000)
    yield {
        "type": "done",
        "answer": "".join(parts),
        "ttft_ms": first if first is not None else total,
        "total_ms": total,
    }
