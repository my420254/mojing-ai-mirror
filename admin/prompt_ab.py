"""管理页提示词对比。

同一句问题让正式版和草稿同时各走一遍主 Agent。回答只通过页面流式返回，不建表。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

from simpleclaw.core.events import ErrorEvent, TextEvent
from simpleclaw.core.loop import ReactLoop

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


class PromptAbError(ValueError):
    """页面可以直接展示的对比错误。"""


def prepare_prompt_pair(
    *,
    file_key: str,
    disk_text: str,
    text_a: str,
    text_b: str,
    question: str,
) -> dict[str, str]:
    """校验这一轮对比。通过后返回两边共用的参数。"""
    target = COMPARE_TARGETS.get(file_key)
    if target is None:
        raise PromptAbError("这个文件不在主 Agent 的稳定提示词里，不能做左右对比")
    asked = question.strip()
    if not asked:
        raise PromptAbError("先写一句要问的话")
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
        "question": asked,
    }


async def iter_prompt_pair(
    main_agent: Any,
    llm: Any,
    prepared: dict[str, str],
) -> AsyncIterator[dict[str, Any]]:
    """A、B 同时开始，谁先出字就先把那一边的事件送出来。"""
    surface = prepared["surface"]
    stage = prepared["stage"]
    disk = prepared["disk"]
    text_b = prepared["text_b"]
    question = prepared["question"]
    if text_b.strip() != disk:
        await main_agent.make_context_builder(
            "prompt_ab_b",
            stage,
            AgentCapabilities(prompt_surface=surface),
            section_replacement=(disk, text_b),
        )

    queue: asyncio.Queue[tuple[str, dict[str, Any] | None]] = asyncio.Queue()
    started = time.perf_counter()

    async def pump(arm: str, tenant: str, arm_text: str) -> None:
        try:
            async for event in _iter_arm(
                main_agent,
                llm,
                tenant=tenant,
                surface=surface,
                stage=stage,
                disk_text=disk,
                arm_text=arm_text,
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
        asyncio.create_task(pump("a", "prompt_ab_a", disk)),
        asyncio.create_task(pump("b", "prompt_ab_b", text_b)),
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
    main_agent: Any,
    llm: Any,
    *,
    tenant: str,
    surface: str,
    stage: str,
    disk_text: str,
    arm_text: str,
    question: str,
    started: float,
) -> AsyncIterator[dict[str, Any]]:
    replacement = None
    if arm_text.strip() != disk_text.strip():
        replacement = (disk_text.strip(), arm_text.strip())
    capabilities = AgentCapabilities(prompt_surface=surface)
    builder = await main_agent.make_context_builder(
        tenant,
        stage,
        capabilities,
        section_replacement=replacement,
    )
    registry = main_agent.make_tool_registry(tenant, stage, capabilities)
    loop = ReactLoop(llm=llm, tool_registry=registry, context_builder=builder)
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
    total = int((time.perf_counter() - started) * 1000)
    yield {
        "type": "done",
        "answer": "".join(parts),
        "ttft_ms": first if first is not None else total,
        "total_ms": total,
    }
