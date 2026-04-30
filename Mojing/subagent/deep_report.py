"""DeepReportSubagent — 深度分析报告子 Agent。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.harness.hooks import PostrunHook
from simpleclaw.subagent.base import SubagentBase
from simpleclaw.tools.registry import ToolRegistry

from Mojing.storage.database import Database
from Mojing.storage.deep_report_repo import DeepReportRepository
from Mojing.storage.document_repo import DocumentRepository
from Mojing.storage.memory_repo import MySQLMemory
from Mojing.storage.session_repo import SessionRepository
from Mojing.storage.topic_repo import TopicRepository

if TYPE_CHECKING:
    from simpleclaw.llm.base import LLMProvider
    from simpleclaw.runtime.side_effects import PostTurnEffects
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository

_PROMPT_PATH = Path(__file__).parent / "prompt" / "deep_report.md"
_MAX_TEXT = 900
_MAX_LIST_ITEMS = 8
_MAX_DEPTH = 4


def _load_prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8").strip()


def _format_deep_report_freshness(report: dict[str, Any]) -> str:
    raw = str(report.get("create_time") or report.get("update_time") or "").strip()
    if not raw:
        return "当前已读取到一份深度分析报告。"

    parsed: datetime | None = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(raw, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        return f"最新深度分析报告生成时间：{raw}。"

    days = (datetime.now().date() - parsed.date()).days
    if days <= 0:
        return f"最新深度分析报告：今天生成（{raw}）。请优先基于这份报告回答用户。"

    freshness = "昨天生成" if days == 1 else f"{days}天前生成"
    return (
        f"最新深度分析报告：{freshness}（{raw}）。请优先基于这份报告回答用户。"
        "如果用户希望了解最新皮肤状态、或问题与这份报告记录的状态有出入，"
        "请主动引导用户去小程序拍一张最新皮肤照，等肌肤分析完成后再生成新的深度报告。"
    )


def _format_deep_report(report: dict[str, Any]) -> str:
    """把两张表 JOIN 后的数据渲染为有限长度的 markdown。"""
    lines = ["## 最新深度分析报告"]
    report_id = str(report.get("report_id") or "").strip()
    if report_id:
        lines.append(f"- 报告 ID：{report_id}")
    if report.get("create_time"):
        lines.append(f"- 生成时间：{report['create_time']}")
    if report.get("strategy_version"):
        lines.append(f"- 策略版本：{report['strategy_version']}")

    sections = [
        ("概览字段", report.get("field_overview")),
        ("概览解读", report.get("analysis_overview")),
        ("信号与成因", report.get("field_decode")),
        ("深层解读", report.get("analysis_decode")),
        ("护理方案字段", report.get("field_secret")),
        ("护理步骤", report.get("analysis_secret")),
        ("追踪字段", report.get("field_track")),
        ("追踪解读", report.get("analysis_track")),
    ]
    for title, value in sections:
        if _is_empty(value):
            continue
        lines.append(f"\n### {title}")
        lines.extend(_render_value(value))

    return "\n".join(lines)


def _render_value(value: Any, *, depth: int = 0) -> list[str]:
    if depth > _MAX_DEPTH:
        return ["- ..."]
    if isinstance(value, dict):
        lines: list[str] = []
        for key, item in value.items():
            if _is_empty(item):
                continue
            label = _label(key)
            if isinstance(item, (dict, list)):
                lines.append(f"- **{label}**")
                for child in _render_value(item, depth=depth + 1):
                    lines.append(f"  {child}")
            else:
                lines.append(f"- **{label}**：{_clip(str(item))}")
        return lines
    if isinstance(value, list):
        lines = []
        for idx, item in enumerate(value[:_MAX_LIST_ITEMS], start=1):
            if _is_empty(item):
                continue
            if isinstance(item, (dict, list)):
                lines.append(f"- 第 {idx} 项")
                for child in _render_value(item, depth=depth + 1):
                    lines.append(f"  {child}")
            else:
                lines.append(f"- {_clip(str(item))}")
        if len(value) > _MAX_LIST_ITEMS:
            lines.append(f"- ...（还有 {len(value) - _MAX_LIST_ITEMS} 项未展开）")
        return lines
    if isinstance(value, str):
        parsed = _try_json(value)
        if parsed is not value:
            return _render_value(parsed, depth=depth)
    return [f"- {_clip(str(value))}"]


def _label(key: Any) -> str:
    text = str(key)
    return text.replace("_", " ").strip() or "字段"


def _clip(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= _MAX_TEXT else text[:_MAX_TEXT] + "..."


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _try_json(text: str) -> Any:
    try:
        return json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return text


class DeepReportSubagent(SubagentBase):
    """深度报告子 Agent 的具体实现。"""

    name = "deep_report"

    def __init__(
        self,
        db: Database,
        document_repo: DocumentRepository,
        llm: "LLMProvider",
        hook_llm: "LLMProvider",
        topic_repo: TopicRepository,
        session_repo: SessionRepository,
        llm_cache_repo: object | None = None,
        endpoint_url: str = "",
        runtime_task_repo: "RuntimeTaskRepository | None" = None,
        post_turn_effects: "PostTurnEffects | None" = None,
    ) -> None:
        self._db = db
        self._document_repo = document_repo
        self._report_repo = DeepReportRepository(db)
        self._topic_repo = topic_repo
        self._endpoint_url = endpoint_url
        self._runtime_task_repo = runtime_task_repo
        self._prompt = _load_prompt()
        from Mojing.config import load_compliance
        self._compliance = load_compliance()

        from Mojing.agent.cold_path import ColdPathHook
        from Mojing.agent.postprocess import PostprocessHook

        self._postprocess_hook: PostrunHook = PostprocessHook(
            llm=hook_llm,
            document_repo=document_repo,
        )
        self._cold_path_hook: PostrunHook = ColdPathHook(
            llm=hook_llm,
            topic_repo=topic_repo,
            cache_repo=llm_cache_repo,
            topic_key_fn=lambda ctx: ctx.session_key,
        )
        self._post_turn_effects = post_turn_effects
        del llm, session_repo

    def session_key_for(self, tenant_key: str) -> str:
        return f"deep_report:{tenant_key}"

    def matches(self, session_key: str) -> bool:
        return session_key.startswith("deep_report:")

    async def make_context_builder(self, tenant_key: str) -> ContextBuilder:
        memory = MySQLMemory(db=self._db, tenant_key=tenant_key, source="deep_report")
        stable = [self._prompt]
        if self._compliance:
            stable.append(self._compliance)
        return ContextBuilder(
            stable_sections=stable,
            memory=memory,
            tenant_key=tenant_key,
            cache_lane="deep_report",
        )

    def make_tool_registry(self, tenant_key: str) -> ToolRegistry:
        del tenant_key
        from Mojing.tools.deep_research import DeepResearchTool

        registry = ToolRegistry()
        registry.register(
            DeepResearchTool(
                endpoint_url=self._endpoint_url,
                document_repo=self._document_repo,
                runtime_task_repo=self._runtime_task_repo,
            )
        )
        return registry

    async def fetch_dynamic_sections(self, tenant_key: str) -> list[str]:
        sections: list[str] = []
        user_md = await self._document_repo.get(tenant_key, "USER.md")
        if user_md and user_md.strip():
            sections.append(user_md.strip())

        latest = await self._report_repo.find_latest(tenant_key)
        if latest:
            sections.append(_format_deep_report_freshness(latest))
            sections.append(_format_deep_report(latest))
        else:
            sections.append(
                "【系统状态】当前没有可用的深度分析报告。"
                "如果用户询问报告内容，请诚实说明暂时还没有报告，不要编造。"
            )
        return sections

    async def fetch_reminder(self, tenant_key: str) -> str | None:
        from Mojing.agent.cold_path import build_reminder
        session_key = self.session_key_for(tenant_key)
        state = await self._topic_repo.get(session_key)
        if not state:
            return None
        return build_reminder(state) or None

    def make_postprocess_hook(self) -> PostrunHook:
        return self._postprocess_hook

    def make_cold_path_hook(self) -> PostrunHook:
        return self._cold_path_hook

    def make_post_turn_effects(self) -> "PostTurnEffects | None":
        return self._post_turn_effects
