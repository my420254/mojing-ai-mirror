"""上下文 Token 估算、锚点迭代摘要压缩(Anchored Iterative Summarization)及探针评测工具。"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from loguru import logger

from Mojing.context.assembler import estimate_message_tokens
from Mojing.llm.messages import (
    AssistantMessage,
    Message,
    UserMessage,
    SystemMessage,
    ToolResultMessage,
)

ANCHORED_SECTION_ORDER: tuple[str, ...] = (
    "用户约束与红线",
    "关键事实与档案凭证",
    "已确认结论与分歧",
    "当前状态与下一步",
)

_CONSTRAINT_KEYWORDS = (
    "过敏",
    "敏感",
    "孕",
    "妊娠",
    "哺乳",
    "备孕",
    "避开",
    "不能用",
    "禁用",
    "严禁",
    "红线",
    "刺痛",
    "耐受",
    "玫瑰痤疮",
    "酒精",
    "乙醇",
)
_ARTIFACT_KEYWORDS = (
    "护肤柜",
    "测肤报告",
    "建档",
    "停用",
    "入柜",
    "报告",
    "档案",
    "日记",
)
_ARTIFACT_ID_RE = re.compile(
    r"(?:cabinet_id|report_id|job_id|product_id|cab-\d+|rep-\d+|job-\d+|id-\d+)",
    re.IGNORECASE,
)
_DECISION_KEYWORDS = (
    "决定",
    "改用",
    "已确认",
    "方案",
    "记下了",
    "建议",
    "优先",
    "修护",
    "稳定屏障",
    "停掉",
    "早上：",
    "晚上：",
    "晨间：",
    "晚间：",
    "洁面",
    "防晒",
)
_NEXT_STEP_KEYWORDS = (
    "下次",
    "下周",
    "提醒",
    "复查",
    "待",
    "明天",
    "今晚",
    "跟进",
    "观察",
)


def estimate_content_tokens(content: Any) -> int:
    if isinstance(content, Message):
        return estimate_message_tokens(content)
    if isinstance(content, str):
        ascii_chars = sum(1 for ch in content if ord(ch) < 128)
        non_ascii = len(content) - ascii_chars
        return max(1, ascii_chars // 4 + int(non_ascii * 1.2))
    if isinstance(content, list):
        return sum(estimate_content_tokens(item) for item in content)
    if isinstance(content, dict):
        return estimate_content_tokens(
            json.dumps(content, ensure_ascii=False, default=str)
        )
    return max(1, len(str(content)) // 3)


_estimate_tokens = estimate_content_tokens


@dataclass(slots=True)
class ContextCompressionEvent:
    reason: str
    dropped_count: int
    summary_text: str = ""
    tokens_before: int = 0
    tokens_after: int = 0
    dropped: list[Any] = field(default_factory=list)
    history_offset_before: int = 0
    history_offset_after: int = 0
    iteration: int = 0
    trigger: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ContextCompressionResult:
    """业务上下文与交互状态传递载体。

    数据规范: 统一跨层通信数据结构，明确字段边界与默认值，便于序列化与全链路排查追踪。
    """
    changed: bool
    dropped: list[Any]
    current: list[Any]
    dropped_count: int
    tokens_before: int
    tokens_after: int
    summary_text: str = ""
    summary_mode: str = "none"
    summary_error: str | None = None
    compression_cycle: int = 0


def strip_historical_images(messages: list[Any]) -> tuple[list[Any], bool]:
    """将较早历史消息中的 ''image_url''/''input_image'' 多模态载荷替换为简短占位文本，以大幅节省视觉 Token。"""
    if len(messages) <= 1:
        return list(messages), False
    out: list[Any] = []
    changed = False
    last_idx = len(messages) - 1
    for idx, msg in enumerate(messages):
        content = getattr(msg, "content", None)
        if idx < last_idx and isinstance(content, list):
            new_parts: list[Any] = []
            msg_changed = False
            for part in content:
                if isinstance(part, dict) and (
                    part.get("type") in {"image_url", "input_image"}
                    or "image_url" in part
                ):
                    new_parts.append({"type": "text", "text": "[历史图片已解析]"})
                    msg_changed = True
                else:
                    new_parts.append(part)
            if msg_changed:
                changed = True
                if hasattr(msg, "model_copy"):
                    msg = msg.model_copy(update={"content": new_parts})
                elif hasattr(msg, "content"):
                    msg.content = new_parts
        out.append(msg)
    return out, changed


def _msg_text(msg: Any) -> str:
    content = getattr(msg, "content", msg)
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            str(p.get("text") or "").strip()
            for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        ]
        return " ".join(p for p in parts if p).strip()
    return str(content or "").strip()


def _format_transcript(messages: Sequence[Any]) -> str:
    lines: list[str] = []
    for msg in messages:
        role = getattr(msg, "type", None) or getattr(msg, "role", "msg")
        txt = _msg_text(msg)
        if txt:
            lines.append(f"[{role}] {txt}")
    return "\n".join(lines)


def _clean_bullet(line: str) -> str:
    text = str(line or "").strip()
    if text.startswith("- ") or text.startswith("* "):
        text = text[2:].strip()
    return text


def _canonical_item_key(item: str) -> str:
    stripped = re.sub(r"^\[c\d+\]\s*", "", str(item or "").strip())
    return re.sub(r"\s+", " ", stripped).lower()


def parse_anchored_summary(text: str) -> dict[str, list[str]]:
    """将结构化 Markdown 锚点摘要文本解析为有序的“分节名称 -> 条目列表”映射。"""
    sections: dict[str, list[str]] = {sec: [] for sec in ANCHORED_SECTION_ORDER}
    current_sec: str | None = None
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("##"):
            heading = line.lstrip("#").strip()
            matched = next(
                (sec for sec in ANCHORED_SECTION_ORDER if sec in heading), None
            )
            current_sec = matched
            continue
        if current_sec is not None:
            item = _clean_bullet(line)
            if item and item not in {"无", "暂无", "无新增", "None"}:
                sections[current_sec].append(item)
    return sections


def extract_anchored_sections(messages: Sequence[Any]) -> dict[str, list[str]]:
    """从待裁剪消息切片中确定性地抽取简洁、去重的领域锚点关键事实(约束、ID、决策等)。"""
    sections: dict[str, list[str]] = {sec: [] for sec in ANCHORED_SECTION_ORDER}
    global_seen: set[str] = set()

    def _add(section: str, clause: str) -> None:
        item = re.sub(
            r"^(?:收到|好的|记下了|嗯+|明白了)[：:，,\s]*", "", clause.strip()
        )[:96]
        if not item:
            return
        canon = re.sub(r"\s+", " ", item).lower()
        if canon in global_seen:
            return
        global_seen.add(canon)
        sections[section].append(item)

    for msg in messages:
        txt = _msg_text(msg)
        if not txt:
            continue
        role = getattr(msg, "type", None) or getattr(msg, "role", "")
        if isinstance(msg, ToolResultMessage) or role == "tool":
            if _ARTIFACT_ID_RE.search(txt) or any(k in txt for k in _ARTIFACT_KEYWORDS):
                _add("关键事实与档案凭证", txt[:120])
            continue
        clauses = [s.strip() for s in re.split(r"[。！？\n，；]+", txt) if s.strip()]
        for clause in clauses:
            if _ARTIFACT_ID_RE.search(clause) or any(
                k in clause for k in _ARTIFACT_KEYWORDS
            ):
                _add("关键事实与档案凭证", clause)
            elif any(k in clause for k in _CONSTRAINT_KEYWORDS):
                _add("用户约束与红线", clause)
            elif any(k in clause for k in _DECISION_KEYWORDS):
                _add("已确认结论与分歧", clause)
            elif any(k in clause for k in _NEXT_STEP_KEYWORDS):
                _add("当前状态与下一步", clause)
    return sections


def merge_anchored_sections(
    existing: dict[str, list[str]],
    incoming: dict[str, list[str]],
    *,
    cycle: int = 1,
    max_items_per_section: int = 10,
) -> dict[str, list[str]]:
    """将既有锚点摘要与新淘汰切片的锚点事实合并，确保早期关键业务约束与偏好永不因滚动摘要而丢失。"""
    merged: dict[str, list[str]] = {sec: [] for sec in ANCHORED_SECTION_ORDER}
    for sec in ANCHORED_SECTION_ORDER:
        seen_keys: set[str] = set()
        combined: list[str] = []
        for raw in list(existing.get(sec, ())) + list(incoming.get(sec, ())):
            item = _clean_bullet(raw)
            if not item or item in {"无", "暂无", "无新增", "None"}:
                continue
            key = _canonical_item_key(item)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            if not re.match(r"^\[c\d+\]\s*", item):
                item = f"[c{cycle}] {item}"
            combined.append(item)
        if len(combined) > max_items_per_section:
            head_keep = max(2, max_items_per_section // 2)
            tail_keep = max_items_per_section - head_keep
            combined = combined[:head_keep] + combined[-tail_keep:]
        merged[sec] = combined
    return merged


def format_anchored_summary(sections: dict[str, list[str]]) -> str:
    lines: list[str] = []
    for sec in ANCHORED_SECTION_ORDER:
        items = sections.get(sec) or []
        if not items:
            continue
        lines.append(f"## {sec}")
        for item in items:
            lines.append(f"- {item}")
    return "\n".join(lines) if lines else "## 用户约束与红线\n- 无"


class ContextCompressor:
    """带容量上限的有界上下文压缩器：实现锚点迭代摘要，并严格保证工具调用对(tool_call/tool_result)原子完整性。"""

    def __init__(
        self,
        *,
        llm: Any | None = None,
        max_tokens: int = 28000,
        target_tokens: int | None = None,
        min_keep_tokens: int = 0,
        keep_recent_messages: int = 0,
        max_messages: int | None = None,
        summary_timeout_s: float = 8.0,
        include_summary_message: bool = False,
    ) -> None:
        self._llm = llm
        self.max_tokens = max_tokens
        self.target_tokens = target_tokens if target_tokens is not None else max_tokens
        self.min_keep_tokens = min_keep_tokens
        self.keep_recent_messages = keep_recent_messages
        self.max_messages = int(max_messages) if max_messages is not None and int(max_messages) > 0 else None
        self._summary_timeout_s = max(0.5, float(summary_timeout_s or 8.0))
        self.include_summary_message = include_summary_message
        self._anchor_states: dict[tuple[str, str], tuple[int, str]] = {}

    def estimate_messages_tokens(self, messages: list[Any]) -> int:
        total = 0
        for msg in messages:
            if isinstance(msg, Message):
                total += estimate_message_tokens(msg)
            else:
                total += estimate_content_tokens(getattr(msg, "content", msg)) + 8
        return total

    def get_session_summary(
        self, *, session_key: str = "", tenant_key: str = ""
    ) -> str:
        """读取指定租户与会话的当前锚点摘要文本（无则空字符串）。"""
        state = self._anchor_states.get((str(tenant_key or ""), str(session_key or "")))
        return state[1] if state else ""

    def get_anchor_state(
        self, *, session_key: str = "", tenant_key: str = ""
    ) -> tuple[int, str]:
        """读取 (compression_cycle, summary_text) 状态元组，供持久化层落库。"""
        state = self._anchor_states.get((str(tenant_key or ""), str(session_key or "")))
        return (int(state[0]), str(state[1])) if state else (0, "")

    def set_anchor_state(
        self,
        *,
        session_key: str = "",
        tenant_key: str = "",
        cycle: int = 0,
        summary_text: str = "",
    ) -> None:
        """冷启动或进程重启后恢复锚点迭代压缩状态。"""
        clean_summary = str(summary_text or "").strip()
        if not clean_summary:
            return
        state_key = (str(tenant_key or ""), str(session_key or ""))
        self._anchor_states[state_key] = (max(0, int(cycle or 0)), clean_summary)

    async def _summarize_dropped_slice(
        self,
        dropped: list[Any],
        *,
        existing_summary: str,
        cycle: int,
    ) -> tuple[str, str, str | None]:
        existing_sections = parse_anchored_summary(existing_summary)
        extractive_sections = extract_anchored_sections(dropped)

        if self._llm is None:
            merged = merge_anchored_sections(
                existing_sections, extractive_sections, cycle=cycle
            )
            return format_anchored_summary(merged), "extractive_anchored", None

        transcript = _format_transcript(dropped)
        prompt_msgs = [
            SystemMessage(
                content=(
                    "你是对话上下文压缩器。请把【新移出窗口的历史消息】与【已有锚点摘要】合并，"
                    "严格输出以下4个Markdown二级标题（不要遗漏任何过敏源、妊娠禁忌、档案/报告ID、已定方案）：\n"
                    "## 用户约束与红线\n## 关键事实与档案凭证\n## 已确认结论与分歧\n## 当前状态与下一步"
                )
            ),
            UserMessage(
                content=(
                    f"【已有锚点摘要】\n{existing_summary or '（无）'}\n\n"
                    f"【新移出窗口的历史消息】\n{transcript}"
                )
            ),
        ]
        try:
            raw_resp = await asyncio.wait_for(
                self._llm.ainvoke(prompt_msgs), timeout=self._summary_timeout_s
            )
            resp_text = _msg_text(raw_resp)
            llm_sections = parse_anchored_summary(resp_text)
            if not any(llm_sections.values()):
                raise ValueError("empty_or_unstructured_summary")
            safety_sections: dict[str, list[str]] = {
                "用户约束与红线": extractive_sections["用户约束与红线"],
                "关键事实与档案凭证": extractive_sections["关键事实与档案凭证"],
                "已确认结论与分歧": [],
                "当前状态与下一步": [],
            }
            step1 = merge_anchored_sections(
                existing_sections, llm_sections, cycle=cycle
            )
            step2 = merge_anchored_sections(step1, safety_sections, cycle=cycle)
            return format_anchored_summary(step2), "llm_anchored", None
        except Exception as exc:
            err = f"llm_summary_failed:{type(exc).__name__}: {exc}"
            logger.warning(
                "ContextCompressor anchored LLM failed, using extractive fallback: {}",
                err,
            )
            merged = merge_anchored_sections(
                existing_sections, extractive_sections, cycle=cycle
            )
            return format_anchored_summary(merged), "extractive_fallback", err

    @staticmethod
    def _ensure_no_orphan_head_tool(
        kept: list[Any], dropped: list[Any]
    ) -> tuple[list[Any], list[Any]]:
        """确保保留窗口头部绝不残留孤立的 ToolResultMessage(缺失对应发起方 AssistantMessage)。"""
        while kept and isinstance(kept[0], ToolResultMessage):
            if (
                dropped
                and isinstance(dropped[-1], AssistantMessage)
                and getattr(dropped[-1], "tool_calls", None)
            ):
                kept.insert(0, dropped.pop())
            else:
                kept.pop(0)
        if (
            dropped
            and isinstance(dropped[-1], AssistantMessage)
            and getattr(dropped[-1], "tool_calls", None)
        ):
            while kept and isinstance(kept[0], ToolResultMessage):
                kept.insert(0, dropped.pop())
        return dropped, kept

    async def compress_window(
        self,
        messages: list[Any],
        *,
        session_key: str = "",
        tenant_key: str = "",
        existing_summary: str = "",
    ) -> ContextCompressionResult:
        state_key = (str(tenant_key or ""), str(session_key or ""))
        prev_cycle, stored_summary = self._anchor_states.get(state_key, (0, ""))
        prior_summary = existing_summary if existing_summary else stored_summary

        stripped_messages, images_stripped = strip_historical_images(messages)
        tokens_before = self.estimate_messages_tokens(messages)
        over_msg_cap = bool(
            self.max_messages is not None
            and len(stripped_messages) > self.max_messages
        )
        if (
            (not over_msg_cap and self.estimate_messages_tokens(stripped_messages) <= self.max_tokens)
            or len(stripped_messages) <= 1
        ):
            tokens_after = self.estimate_messages_tokens(stripped_messages)
            return ContextCompressionResult(
                changed=images_stripped,
                dropped=[],
                current=stripped_messages,
                dropped_count=0,
                tokens_before=tokens_before,
                tokens_after=tokens_after,
                summary_text=prior_summary,
                summary_mode="none" if not prior_summary else "retained",
                compression_cycle=prev_cycle,
            )
        messages = stripped_messages

        n = len(messages)
        max_split_idx = (
            max(0, n - int(self.keep_recent_messages))
            if int(self.keep_recent_messages or 0) > 0
            else n - 1
        )
        split_idx = (
            min(max_split_idx, max(0, n - self.max_messages))
            if over_msg_cap and self.max_messages is not None
            else 0
        )
        while split_idx < max_split_idx:
            kept_tokens = self.estimate_messages_tokens(messages[split_idx:])
            if kept_tokens <= self.target_tokens:
                break
            next_kept_tokens = self.estimate_messages_tokens(messages[split_idx + 1 :])
            if self.min_keep_tokens and next_kept_tokens < self.min_keep_tokens:
                break
            split_idx += 1

        def _is_user_msg(m: Any) -> bool:
            r = getattr(m, "type", None) or getattr(m, "role", "")
            return r in ("human", "user")

        if over_msg_cap and self.max_messages is not None and not _is_user_msg(messages[split_idx]):
            fwd = split_idx + 1
            while fwd <= max_split_idx and not _is_user_msg(messages[fwd]):
                fwd += 1
            if fwd <= max_split_idx and _is_user_msg(messages[fwd]):
                split_idx = fwd

        while split_idx > 0:
            if _is_user_msg(messages[split_idx]):
                break
            split_idx -= 1
        if split_idx <= 0:
            _, safe_msgs = self._ensure_no_orphan_head_tool(list(messages), [])
            tokens_after = self.estimate_messages_tokens(safe_msgs)
            return ContextCompressionResult(
                changed=images_stripped,
                dropped=[],
                current=safe_msgs,
                dropped_count=0,
                tokens_before=tokens_before,
                tokens_after=tokens_after,
                summary_text=prior_summary,
                summary_mode="none" if not prior_summary else "retained",
                compression_cycle=prev_cycle,
            )

        dropped, kept = self._ensure_no_orphan_head_tool(
            list(messages[split_idx:]), list(messages[:split_idx])
        )
        real_dropped = [
            m
            for m in dropped
            if not (isinstance(m, SystemMessage) and getattr(m, "name", None) == "anchored_summary")
        ]
        next_cycle = prev_cycle + 1
        summary_text, summary_mode, summary_error = await self._summarize_dropped_slice(
            real_dropped,
            existing_summary=prior_summary,
            cycle=next_cycle,
        )
        if state_key != ("", ""):
            self._anchor_states[state_key] = (next_cycle, summary_text)

        out_current = list(kept)
        if self.include_summary_message and summary_text:
            out_current = [
                SystemMessage(content=summary_text, name="anchored_summary"),
                *out_current,
            ]

        tokens_after = self.estimate_messages_tokens(out_current)
        return ContextCompressionResult(
            changed=True,
            dropped=real_dropped,
            current=out_current,
            dropped_count=len(real_dropped),
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            summary_text=summary_text,
            summary_mode=summary_mode,
            summary_error=summary_error,
            compression_cycle=next_cycle,
        )

    async def maybe_compress(
        self,
        messages: list[Any],
        *,
        session_key: str = "",
        tenant_key: str = "",
        existing_summary: str = "",
    ) -> list[Any]:
        res = await self.compress_window(
            messages,
            session_key=session_key,
            tenant_key=tenant_key,
            existing_summary=existing_summary,
        )
        return res.current


@dataclass(frozen=True, slots=True)
class CompressionProbe:
    probe_type: Literal["recall", "artifact", "decision", "continuity"]
    question: str
    required_terms: tuple[str, ...]
    forbidden_terms: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProbeScore:
    probe_type: str
    question: str
    passed: bool
    missing_terms: tuple[str, ...] = ()
    hit_forbidden: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProbeEvalReport:
    results: tuple[ProbeScore, ...]
    passed_count: int
    total_count: int
    pass_rate: float


@dataclass(frozen=True, slots=True)
class CompressionABComparison:
    naive_report: ProbeEvalReport
    anchored_report: ProbeEvalReport
    tokens_before: int
    naive_tokens: int
    anchored_tokens: int


def evaluate_compression_probes(
    context_text: str, probes: Sequence[CompressionProbe]
) -> ProbeEvalReport:
    """通过召回(Recall)、产物引用(Artifact)、决策与连贯性四维探针评测上下文压缩的信息保留度。"""
    body = str(context_text or "")
    scores: list[ProbeScore] = []
    for p in probes:
        missing = tuple(term for term in p.required_terms if term not in body)
        hit_bad = tuple(term for term in p.forbidden_terms if term in body)
        scores.append(
            ProbeScore(
                probe_type=p.probe_type,
                question=p.question,
                passed=(not missing and not hit_bad),
                missing_terms=missing,
                hit_forbidden=hit_bad,
            )
        )
    passed_count = sum(1 for s in scores if s.passed)
    total = len(scores)
    return ProbeEvalReport(
        results=tuple(scores),
        passed_count=passed_count,
        total_count=total,
        pass_rate=(passed_count / total) if total else 1.0,
    )


async def compare_compression_strategies(
    compressor: ContextCompressor,
    messages: list[Any],
    probes: Sequence[CompressionProbe],
    *,
    session_key: str = "",
    tenant_key: str = "",
) -> CompressionABComparison:
    """对比朴素滑窗截断与“锚点增量摘要 + 最近保留窗口”策略的信息保留率 A/B 基准测试函数。"""
    res = await compressor.compress_window(
        messages, session_key=session_key, tenant_key=tenant_key
    )
    naive_text = _format_transcript(res.current)
    anchored_text = f"{res.summary_text}\n\n{naive_text}".strip()
    summary_tokens = (
        estimate_content_tokens(res.summary_text) if res.summary_text else 0
    )
    return CompressionABComparison(
        naive_report=evaluate_compression_probes(naive_text, probes),
        anchored_report=evaluate_compression_probes(anchored_text, probes),
        tokens_before=res.tokens_before,
        naive_tokens=res.tokens_after,
        anchored_tokens=res.tokens_after + summary_tokens,
    )
