"""DeepReportSubagent — 深度分析报告子 Agent（V2：reportId + 三表 JOIN）。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.context.providers import (
    AttentionPacket,
    ContextBuildContext,
    ContextSection,
    MemoryDynamicContextProvider,
)
from simpleclaw.harness.hooks import PostrunHook
from simpleclaw.subagent.base import SubagentBase
from simpleclaw.tools.registry import ToolRegistry

from Mojing.storage.database import Database
from Mojing.storage.deep_report_repo import DeepReportRepository
from Mojing.storage.document_repo import DocumentRepository
from Mojing.storage.memory_repo import MySQLMemory
from Mojing.storage.session_repo import SessionRepository
from Mojing.storage.topic_repo import TopicRepository
from Mojing.context import TopicAttentionProvider

if TYPE_CHECKING:
    from simpleclaw.llm.base import LLMProvider
    from simpleclaw.runtime.side_effects import PostTurnEffects
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository

_PROMPT_PATH = Path(__file__).parent / "prompt" / "deep_report.md"
_MAX_TEXT = 900
_MAX_LIST_ITEMS = 8
_MAX_DEPTH = 4

_NO_REPORT_NOTICE = (
    "【系统状态】当前没有可用的深度分析报告。"
    "如果用户询问报告内容，请诚实说明暂时还没有报告，不要编造；"
    "可以引导她去小程序拍一张最新皮肤照，等肌肤分析完成后再生成新的深度报告。"
)
_REPORT_ID_NOT_FOUND_NOTICE = (
    "【系统状态】当前指定的深度分析报告不可用。"
    "如果用户询问这份报告，请说明这份报告暂时没有找到、尚未完成，或不属于当前用户；"
    "不要改读其他报告来回答。"
)
_REPORT_PENDING_STATUSES = {"queued", "running", "triggered"}


def _to_context_sections(sections: list[str]) -> list[ContextSection]:
    return [
        ContextSection(content=section, source="deep_report")
        for section in sections
        if section and section.strip()
    ]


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


# ---------------------------------------------------------------------------
# 三表 JOIN 报告渲染：按 docs/深度报告模块/深度报告模块文档.md §5 聚合规则
# ---------------------------------------------------------------------------

def _format_deep_report(report: dict[str, Any]) -> str:
    """把三表 JOIN 后的数据渲染为 4 段 pageData 风格的有限长度 markdown。

    覆盖 5 内容板块：
      ① 五维量化评分        — overview.radarDimensions（slow 骨架 + agent 评分）
      ② 完整肤质分型        — overview.skinAttribute（slow oilType/stage + agent introText）
      ③ 肌肤小信号 + 区域 + 成因 — decode.signals（slow 区域骨架 + deep 中西医成因 + agent aiAnalysis）
      ④ 长期护理方案        — secret（deep morning/evening/internal Steps + agent 标题/focusTags）
      ⑤ 成长趋势轨迹        — track（slow signalItems + agent dayProgress）

    `slow.secret_json` 按聚合规则不渲染，避免覆盖 deep 的护肤步骤。
    """
    lines = ["## 最新深度分析报告"]
    report_id = str(report.get("report_id") or "").strip()
    if report_id:
        lines.append(f"- 报告 ID：{report_id}")
    if report.get("create_time"):
        lines.append(f"- 生成时间：{report['create_time']}")
    if report.get("strategy_version"):
        lines.append(f"- 策略版本：{report['strategy_version']}")
    if report.get("summary"):
        lines.append(f"- 摘要：{_clip(str(report['summary']))}")

    overview = _merge_overview(
        slow=report.get("slow_overview"),
        agent=report.get("agent_overview"),
    )
    if not _is_empty(overview):
        lines.append("\n### Overview（五维评分 + 肤质分型）")
        lines.extend(_render_value(overview))

    decode = _merge_decode(
        slow=report.get("slow_decode"),
        deep=report.get("deep_decode"),
        agent=report.get("agent_decode"),
    )
    if not _is_empty(decode):
        lines.append("\n### Decode（信号 + 区域 + 成因 + AI 解读）")
        lines.extend(_render_value(decode))

    secret = _merge_secret(
        deep=report.get("deep_secret"),
        agent=report.get("agent_secret"),
    )
    if not _is_empty(secret):
        lines.append("\n### Secret（长期护理方案）")
        lines.extend(_render_value(secret))

    track = _merge_track(
        slow=report.get("slow_track"),
        agent=report.get("agent_track"),
    )
    if not _is_empty(track):
        lines.append("\n### Track（成长趋势）")
        lines.extend(_render_value(track))

    return "\n".join(lines)


def _merge_overview(*, slow: Any, agent: Any) -> dict[str, Any]:
    """slow 骨架 + agent 评分，按 dimensionCode 合并 radarDimensions。"""
    slow_o = _coerce_dict(slow)
    agent_o = _coerce_dict(agent)

    merged: dict[str, Any] = {}

    radar = _merge_dim_list(
        slow_o.get("radarDimensions"),
        agent_o.get("radarDimensions"),
        key="dimensionCode",
    )
    if radar:
        merged["radarDimensions"] = radar

    intro = agent_o.get("introText")
    if not _is_empty(intro):
        merged["introText"] = intro

    signal = _merge_dict(slow_o.get("signal"), agent_o.get("signal"))
    if not _is_empty(signal):
        merged["signal"] = signal

    skin_attr = _merge_dict(slow_o.get("skinAttribute"), agent_o.get("skinAttribute"))
    if not _is_empty(skin_attr):
        merged["skinAttribute"] = skin_attr

    return merged


def _merge_decode(*, slow: Any, deep: Any, agent: Any) -> dict[str, Any]:
    """slow 骨架 + deep 中西医成因 + agent AI 解读，按 name 合并 signals。"""
    slow_d = _coerce_dict(slow)
    deep_d = _coerce_dict(deep)
    agent_d = _coerce_dict(agent)

    merged: dict[str, Any] = {}

    banner = agent_d.get("bannerText")
    if not _is_empty(banner):
        merged["bannerText"] = banner

    signals = _merge_signals(
        slow_d.get("signals"),
        deep_d.get("signals"),
        agent_d.get("signals"),
    )
    if signals:
        merged["signals"] = signals
    return merged


def _merge_secret(*, deep: Any, agent: Any) -> dict[str, Any]:
    """deep 步骤 + agent 标题/focusTags；slow.secret_json 按聚合规则不参与。"""
    deep_s = _coerce_dict(deep)
    agent_s = _coerce_dict(agent)

    merged: dict[str, Any] = {}
    for key in ("introText", "focusTags", "morningTitle", "eveningTitle", "internalTitle"):
        value = agent_s.get(key)
        if not _is_empty(value):
            merged[key] = value
    for key in ("morningSteps", "eveningSteps", "internalSteps"):
        value = deep_s.get(key)
        if not _is_empty(value):
            merged[key] = value
    return merged


def _merge_track(*, slow: Any, agent: Any) -> dict[str, Any]:
    """slow signalItems + agent dayProgress。"""
    slow_t = _coerce_dict(slow)
    agent_t = _coerce_dict(agent)

    merged: dict[str, Any] = {}
    items = slow_t.get("signalItems")
    if not _is_empty(items):
        merged["signalItems"] = items
    day = agent_t.get("dayProgress")
    if not _is_empty(day):
        merged["dayProgress"] = day
    return merged


def _merge_dim_list(
    primary: Any,
    secondary: Any,
    *,
    key: str,
) -> list[dict[str, Any]]:
    """按指定 key 合并两个 dict 列表，primary 在前，secondary 字段叠加上去。"""
    primary_list = primary if isinstance(primary, list) else []
    secondary_list = secondary if isinstance(secondary, list) else []
    secondary_idx: dict[str, dict[str, Any]] = {}
    for item in secondary_list:
        if isinstance(item, dict) and item.get(key):
            secondary_idx[str(item[key])] = item

    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in primary_list:
        if not isinstance(item, dict):
            continue
        code = str(item.get(key) or "")
        combined = dict(item)
        if code and code in secondary_idx:
            for k, v in secondary_idx[code].items():
                if not _is_empty(v):
                    combined[k] = v
            seen.add(code)
        merged.append(combined)
    for code, item in secondary_idx.items():
        if code not in seen:
            merged.append(dict(item))
    return merged


def _merge_signals(
    slow_signals: Any,
    deep_signals: Any,
    agent_signals: Any,
) -> list[dict[str, Any]]:
    """按 name 合并三表 signals；agent.analysisImages 前插到 images 数组。"""
    def _index(items: Any) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        if not isinstance(items, list):
            return result
        for item in items:
            if isinstance(item, dict) and item.get("name"):
                result[str(item["name"])] = item
        return result

    slow_idx = _index(slow_signals)
    deep_idx = _index(deep_signals)
    agent_idx = _index(agent_signals)

    names: list[str] = []
    seen: set[str] = set()
    for src in (slow_signals, deep_signals, agent_signals):
        if not isinstance(src, list):
            continue
        for item in src:
            if isinstance(item, dict) and item.get("name"):
                name = str(item["name"])
                if name not in seen:
                    seen.add(name)
                    names.append(name)

    merged: list[dict[str, Any]] = []
    for name in names:
        combined: dict[str, Any] = {}
        # 合并优先级：slow → deep → agent（同字段后写入者胜出，agent 最权威）
        for src in (slow_idx, deep_idx, agent_idx):
            payload = src.get(name) or {}
            for k, v in payload.items():
                if not _is_empty(v):
                    combined[k] = v
        # analysisImages 前插到 images，符合前端聚合后的约定
        analysis_imgs = combined.pop("analysisImages", None)
        if isinstance(analysis_imgs, list) and analysis_imgs:
            base_images = combined.get("images") if isinstance(combined.get("images"), list) else []
            combined["images"] = list(analysis_imgs) + list(base_images)
        merged.append(combined)
    return merged


def _merge_dict(primary: Any, secondary: Any) -> dict[str, Any]:
    primary_d = _coerce_dict(primary)
    secondary_d = _coerce_dict(secondary)
    merged: dict[str, Any] = {}
    for k, v in primary_d.items():
        if not _is_empty(v):
            merged[k] = v
    for k, v in secondary_d.items():
        if not _is_empty(v):
            merged[k] = v
    return merged


def _coerce_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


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
    """深度报告子 Agent 的具体实现（V2：reportId + 三表 JOIN）。"""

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
        image_repo: "ImageRepository | None" = None,
        post_turn_effects: "PostTurnEffects | None" = None,
    ) -> None:
        self._db = db
        self._document_repo = document_repo
        self._report_repo = DeepReportRepository(db)
        self._topic_repo = topic_repo
        self._endpoint_url = endpoint_url
        self._runtime_task_repo = runtime_task_repo
        self._image_repo = image_repo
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
        stable = [self._prompt]
        if self._compliance:
            stable.append(self._compliance)
        return ContextBuilder(
            stable_sections=stable,
            stable_prompt_providers=self.make_stable_prompt_providers(tenant_key),
            dynamic_context_providers=self.make_dynamic_context_providers(tenant_key),
            attention_providers=self.make_attention_providers(tenant_key),
            tenant_key=tenant_key,
            cache_lane="deep_report",
        )

    def make_dynamic_context_providers(self, tenant_key: str):
        memory = MySQLMemory(db=self._db, tenant_key=tenant_key, source="deep_report")
        return [MemoryDynamicContextProvider(memory)]

    def make_tool_registry(self, tenant_key: str) -> ToolRegistry:
        del tenant_key
        from Mojing.tools.deep_research import DeepResearchTool
        from simpleclaw.harness.lifecycle import ToolLifecycle
        from Mojing.harness.readiness import DeepReportReadiness, ImageAnalysisReadiness
        from Mojing.harness.tool_gates import DeepReportGate

        image_analysis_readiness = ImageAnalysisReadiness(
            image_repo=self._image_repo,
            document_repo=self._document_repo,
        )
        readiness = DeepReportReadiness(
            document_repo=self._document_repo,
            image_repo=self._image_repo,
            image_analysis_readiness=image_analysis_readiness,
            runtime_task_repo=self._runtime_task_repo,
            deep_report_repo=self._report_repo,
        )
        registry = ToolRegistry(
            tool_lifecycle=ToolLifecycle(before_tool_hooks=[DeepReportGate(readiness)]),
        )
        registry.register(
            DeepResearchTool(
                endpoint_url=self._endpoint_url,
                document_repo=self._document_repo,
                runtime_task_repo=self._runtime_task_repo,
            )
        )
        return registry

    async def fetch_dynamic_context_sections(
        self,
        tenant_key: str,
        *,
        message: str = "",
        media: list[str] | None = None,
        report_id: str | None = None,
    ) -> list[ContextSection]:
        """每轮注入 USER.md + 三表 JOIN 后的报告 markdown。

        reportId 显式传入时只读指定报告；未命中不静默降级到 latest。
        未传 reportId 时先看最近 runtime task 状态，避免在新报告生成中误读旧报告。

        DB 异常静默降级到层 3，对话不阻断。
        """
        del message, media
        sections: list[str] = []
        rid = (report_id or "").strip()

        try:
            user_md = await self._document_repo.get(tenant_key, "USER.md")
            if user_md and user_md.strip():
                sections.append(user_md.strip())
        except Exception as exc:
            logger.warning("deep_report fetch USER.md failed: tenant={} err={}", tenant_key, exc)

        if not rid:
            task_notice = await self._runtime_task_notice(tenant_key)
            if task_notice:
                return _to_context_sections(sections)

        report = await self._load_report(tenant_key, report_id=rid)
        if report is None:
            sections.append(_REPORT_ID_NOT_FOUND_NOTICE if rid else _NO_REPORT_NOTICE)
            return _to_context_sections(sections)

        try:
            sections.append(_format_deep_report_freshness(report))
            sections.append(_format_deep_report(report))
        except Exception as exc:
            logger.warning("deep_report render failed: tenant={} err={}", tenant_key, exc)
            sections.append(_NO_REPORT_NOTICE)
        return _to_context_sections(sections)

    async def _load_report(
        self,
        tenant_key: str,
        *,
        report_id: str | None,
    ) -> dict[str, Any] | None:
        """显式 reportId 只读指定报告；未传 reportId 才读 latest。"""
        rid = (report_id or "").strip()
        if rid:
            try:
                return await self._report_repo.find_by_report_id_full(tenant_key, rid)
            except Exception as exc:
                logger.warning(
                    "deep_report find_by_report_id_full failed: tenant={} report_id={} err={}",
                    tenant_key, rid, exc,
                )
                return None

        try:
            return await self._report_repo.find_latest_full(tenant_key)
        except Exception as exc:
            logger.warning(
                "deep_report find_latest_full failed: tenant={} err={}",
                tenant_key, exc,
            )
            return None

    async def _runtime_task_notice(self, tenant_key: str) -> str | None:
        if self._runtime_task_repo is None:
            return None
        try:
            latest_task = await self._runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type="deep_research",
            )
        except Exception as exc:
            logger.warning("deep_report fetch runtime task failed: tenant={} err={}", tenant_key, exc)
            return None
        if not latest_task:
            return None

        status = str(latest_task.get("status") or "").strip().lower()
        updated = latest_task.get("updated_at") or latest_task.get("created_at") or ""
        if status in _REPORT_PENDING_STATUSES:
            return (
                "【系统状态】最近一次深度分析报告仍在生成中"
                f"（状态：{status}，更新时间：{updated}）。"
                "如果用户询问报告内容，请说明报告还在生成，不要读取旧报告或编造结论。"
            )
        if status == "failed":
            last_error = str(latest_task.get("last_error") or "").strip()
            detail = f"内部失败原因：{last_error}。" if last_error else ""
            return (
                "【系统状态】最近一次深度分析报告生成失败"
                f"（更新时间：{updated}）。"
                f"{detail}"
                "如果用户询问报告内容，请说明这次报告暂时没有生成成功，可以稍后重试。"
            )
        return None

    async def fetch_attention_packets(
        self,
        tenant_key: str,
        *,
        message: str = "",
        media: list[str] | None = None,
        report_id: str | None = None,
    ) -> list[AttentionPacket]:
        del message, media
        packets: list[AttentionPacket] = []
        ctx = ContextBuildContext(history=[], query="", tenant_key=tenant_key)

        topic_repo = getattr(self, "_topic_repo", None)
        if topic_repo is not None:
            provider = TopicAttentionProvider(
                topic_repo=topic_repo,
                source="deep_report_topic_reminder",
                placement="before_last_user",
                session_key_for=self.session_key_for,
            )
            packets.extend(await provider.collect_attention(ctx))

        if not (report_id or "").strip():
            task_notice = await self._runtime_task_notice(tenant_key)
            if task_notice:
                packets.append(AttentionPacket(
                    content=task_notice,
                    source="deep_report_runtime_status",
                    priority=35,
                    lifetime="until_changed",
                    placement="after_history",
                ))

        return packets

    def make_postprocess_hook(self) -> PostrunHook:
        return self._postprocess_hook

    def make_cold_path_hook(self) -> PostrunHook:
        return self._cold_path_hook

    def make_post_turn_effects(self) -> "PostTurnEffects | None":
        return self._post_turn_effects
