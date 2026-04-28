"""RecallMemoryTool — 长期记忆按需召回工具。

执行流程（对主 Agent 透明）：
  1. set_context() 在每轮 turn 开始时被 set_turn_context 自动调用
  2. 若 query 命中 recall 关键词，立即 asyncio.create_task 启动后台预热
  3. 主 Agent 第一轮 ReAct：先输出"稍等～"，再调用此工具
  4. execute() await 预热任务（通常此时已完成）→ 返回 full recalled content
  5. 主 Agent 第二轮 ReAct：ToolResult 在历史中，直接给出完整答案

needs_followup=True：保证 ToolResult 写入 loop.messages，触发第二轮 ReAct。
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from loguru import logger

from simpleclaw.llm.chunks import TextChunk
from simpleclaw.tools.base import Tool, ToolResult

if TYPE_CHECKING:
    from simpleclaw.llm.base import LLMProvider
    from Mojing.storage.memory_repo import MySQLMemory


_RECALL_KEYWORDS = frozenset({
    "上次", "上回", "之前", "以前", "前几天", "前几轮",
    "上周", "上个月", "昨天", "那天", "那次", "那个时候", "当时",
    "记得", "记不得", "记不住", "忘了", "忘记",
    "你说过", "你推荐的", "你提过", "说的那个", "推荐过",
    "你之前", "我们之前", "我之前",
})

_MAX_RECALL_TOPICS = 3

_LITE_SELECT_PROMPT = """\
从以下长期记忆话题中，选出与用户问题最相关的话题编号（最多 {limit} 个）。
只返回严格 JSON 数组，如 [1, 3]，没有相关话题则返回 []。不要 markdown，不要解释。

用户问题：{query}

话题列表：
{index}"""


def needs_memory_recall(query: str) -> bool:
    """判断 query 是否需要触发记忆召回。"""
    return any(kw in query for kw in _RECALL_KEYWORDS)


class RecallMemoryTool(Tool):
    """按需召回长期记忆，供主 Agent 第二轮 ReAct 使用。"""

    name = "recall_memory"
    description = (
        "从长期记忆中召回与用户问题相关的历史信息。"
        "调用此工具前，必须先输出一句温暖简短的回应（如「嗯，让我想想～」）告知用户稍等。"
    )
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
    }
    needs_followup = True

    def __init__(
        self,
        *,
        llm: "LLMProvider",
        memory: "MySQLMemory",
    ) -> None:
        self._llm = llm
        self._memory = memory
        self._query = ""
        self._prefetch_task: asyncio.Task | None = None

    def set_context(self, *, query: str = "", **_) -> None:
        self._query = query
        self._prefetch_task = None
        if query and needs_memory_recall(query):
            matched_kws = [kw for kw in _RECALL_KEYWORDS if kw in query]
            logger.info("recall_memory 预热启动: query={!r} matched_keywords={}", query[:60], matched_kws)
            self._prefetch_task = asyncio.create_task(self._prefetch(query))

    async def execute(self, **_) -> ToolResult:
        if self._prefetch_task is None:
            logger.info("recall_memory execute: no prefetch task (query did not match recall keywords)")
            return ToolResult(content="（无相关历史记忆）")
        prefetch_done = self._prefetch_task.done()
        logger.info("recall_memory execute: awaiting prefetch (already_done={})", prefetch_done)
        try:
            recalled = await self._prefetch_task
        except Exception as exc:
            logger.warning("recall_memory 预热失败: {}", exc)
            return ToolResult(content="（记忆召回失败，请直接根据已知信息回答）")
        logger.info("recall_memory execute: result_len={} content_preview={!r}",
                    len(recalled or ""), (recalled or "")[:80])
        return ToolResult(content=recalled or "（未找到相关历史记忆）")

    # ------------------------------------------------------------------
    # 内部：预热流程
    # ------------------------------------------------------------------

    async def _prefetch(self, query: str) -> str:
        """Stage 1 关键词匹配 + Stage 2 轻量 LLM 选择器 → 取全文 → 格式化。"""
        all_items = await self._memory.retrieve(top_k=20)
        logger.info("recall_memory _prefetch: memory_items_fetched={}", len(all_items))
        if not all_items:
            return ""

        # 两个 stage 并行跑
        kw_task  = asyncio.create_task(_keyword_match_async(query, all_items))
        lm_task  = asyncio.create_task(self._lite_model_select(query, all_items))
        kw_ids, lm_ids = await asyncio.gather(kw_task, lm_task)
        logger.info("recall_memory _prefetch: kw_ids={} lm_ids={} → using={}",
                    kw_ids, lm_ids, "lm" if lm_ids else "kw")

        chosen_ids = lm_ids if lm_ids else kw_ids
        if not chosen_ids:
            logger.info("recall_memory _prefetch: no items selected, returning empty")
            return ""

        chosen_items = [all_items[i] for i in chosen_ids if i < len(all_items)]
        if not chosen_items:
            return ""

        logger.info("recall_memory _prefetch: selected_keys={}",
                    [item.key for item in chosen_items])
        parts = ["# 相关历史记忆"]
        for item in chosen_items:
            parts.append(f"## {item.key}\n\n{item.content}")
        return "\n\n".join(parts)

    async def _lite_model_select(self, query: str, items: list) -> list[int]:
        """让轻量 LLM 从记忆索引里选出最相关的话题编号（1-based → 0-based）。"""
        index_lines = "\n".join(
            f"{i + 1}. {item.key} — {item.description or item.content[:60]}"
            for i, item in enumerate(items)
        )
        prompt = _LITE_SELECT_PROMPT.format(
            limit=_MAX_RECALL_TOPICS,
            query=query,
            index=index_lines,
        )
        logger.debug("recall lite_select prompt index:\n{}", index_lines)
        raw = ""
        try:
            async for chunk in self._llm.stream_with_retry(
                [{"role": "user", "content": prompt}],
                max_tokens=64,
                temperature=0.0,
            ):
                if isinstance(chunk, TextChunk):
                    raw += chunk.token
            raw = raw.strip()
            logger.info("recall lite_select raw_output={!r}", raw)
            result = json.loads(raw)
            if isinstance(result, list):
                return [int(x) - 1 for x in result if isinstance(x, int) and x >= 1]
        except Exception as exc:
            logger.warning("recall lite_select 失败: {} raw={!r}", exc, raw[:80])
        return []


# ------------------------------------------------------------------
# 辅助函数
# ------------------------------------------------------------------

async def _keyword_match_async(query: str, items: list) -> list[int]:
    """关键词匹配（纯 CPU，包装成 async 以便 gather 并行）。"""
    return _keyword_match(query, items)


def _keyword_match(query: str, items: list) -> list[int]:
    """返回与 query 有关键词交集的条目索引（0-based），按命中数排序。"""
    scored: list[tuple[int, int]] = []
    for i, item in enumerate(items):
        haystack = f"{item.key} {item.description}".lower()
        tokens   = _tokenize(haystack)
        hits = sum(1 for t in tokens if t in query)
        if hits:
            scored.append((i, hits))
    scored.sort(key=lambda x: -x[1])
    return [i for i, _ in scored[:_MAX_RECALL_TOPICS]]


def _tokenize(text: str) -> list[str]:
    """简单分词：按空格切词 + 2-gram 字符切片（兼容中文）。"""
    tokens = text.split()
    tokens += [text[j: j + 2] for j in range(len(text) - 1)]
    return tokens
