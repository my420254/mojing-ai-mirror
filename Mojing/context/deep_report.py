"""Deep report context and attention providers.

This module mirrors the skin diary sub-agent shape: the sub-agent only wires
provider groups, while this module owns deep-report-specific DB reads and
wording.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from loguru import logger

from simpleclaw.context.providers import (
    AttentionPacket,
    ContextBuildContext,
    ContextSection,
)

from Mojing.context.providers import DocumentContextProvider, DocumentContextSpec
from Mojing.evidence import route_evidence_query
from Mojing.harness.readiness.base import normalize_status
from Mojing.runtime.task_types import MojingTaskType

if TYPE_CHECKING:
    from Mojing.storage.deep_report_repo import DeepReportRepository
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository


_MAX_TEXT = 900
_MAX_LIST_ITEMS = 8
_MAX_DEPTH = 4
_REPORT_PENDING_STATUSES = {"queued", "running", "wait_external"}
_REPORT_BLOCKING_STATUSES = {"queued", "running", "wait_external", "failed"}
_STATUS_QUERY_CUES = (
    "好了没",
    "好了吗",
    "生成了吗",
    "生成好",
    "出来了吗",
    "出来没",
    "还要多久",
    "完成了吗",
    "失败了吗",
    "深度报告",
    "深度分析",
    "报告",
)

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


def deep_report_document_provider(document_repo) -> DocumentContextProvider:
    """Dynamic tenant documents used by the deep report sub-agent."""

    return DocumentContextProvider(
        document_repo=document_repo,
        specs=[
            DocumentContextSpec("USER.md", _plain_document),
            DocumentContextSpec("SOUL.md", _format_soul_document),
            DocumentContextSpec("BOUNDARIES.md", _format_boundaries_document),
        ],
        source="deep_report_documents",
    )


@dataclass(slots=True)
class DeepReportContextProvider:
    """Inject the selected/latest deep report, without stale-report leakage."""

    report_repo: "DeepReportRepository"
    runtime_task_repo: "RuntimeTaskRepository | None" = None
    source: str = "deep_report"

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        report_id = str(ctx.metadata.get("report_id") or "").strip()

        if not report_id:
            task = await self._latest_task(ctx.tenant_key)
            status = _task_status(task)
            if status in _REPORT_BLOCKING_STATUSES:
                return []

        report = await self._load_report(ctx.tenant_key, report_id=report_id)
        if report is None:
            notice = _REPORT_ID_NOT_FOUND_NOTICE if report_id else _NO_REPORT_NOTICE
            return [ContextSection(content=notice, source=self.source)]

        sections = [
            _format_deep_report_freshness(report),
            _format_deep_report(report),
        ]
        return [
            ContextSection(content=section, source=self.source)
            for section in sections
            if section and section.strip()
        ]

    async def _latest_task(self, tenant_key: str) -> dict[str, Any] | None:
        if self.runtime_task_repo is None:
            return None
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.DEEP_RESEARCH,
            )
        except Exception as exc:
            logger.warning("deep_report context fetch runtime task failed: tenant={} err={}", tenant_key, exc)
            return None

    async def _load_report(
        self,
        tenant_key: str,
        *,
        report_id: str,
    ) -> dict[str, Any] | None:
        if report_id:
            try:
                return await self.report_repo.find_by_report_id_full(tenant_key, report_id)
            except Exception as exc:
                logger.warning(
                    "deep_report find_by_report_id_full failed: tenant={} report_id={} err={}",
                    tenant_key, report_id, exc,
                )
                return None

        try:
            return await self.report_repo.find_latest_full(tenant_key)
        except Exception as exc:
            logger.warning("deep_report find_latest_full failed: tenant={} err={}", tenant_key, exc)
            return None


@dataclass(slots=True)
class DeepReportEvidenceAttentionProvider:
    """Hint the deep report agent to retrieve evidence only when needed."""

    source: str = "deep_report_evidence_hint"
    priority: int = 12
    placement: str = "before_last_user"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        route = route_evidence_query(
            ctx.query,
            has_current_media=bool(ctx.metadata.get("image_just_uploaded")),
        )
        if route.kind == "none":
            return []

        if route.kind == "historical_image":
            content = (
                "【需要补充历史图片证据】用户在深度报告会话里询问之前/历史照片里的肤况。"
                "请先简短接住，然后调用 retrieve_evidence(route=historical_image)。"
                "工具返回历史图片后再结合报告内容回答；不要凭记忆判断，也不要把本轮新图说成历史图。"
            )
        else:
            content = (
                "【需要补充历史文字证据】用户在深度报告会话里询问之前聊过、建议过或记录过的内容。"
                "请先简短接住，然后调用 retrieve_evidence(route=text_memory)。"
                "工具返回后结合深度报告和召回内容回答；内容为空或不相关时要诚实说明。"
            )

        return [AttentionPacket(
            content=content,
            source=self.source,
            priority=self.priority,
            lifetime="one_turn",
            placement=self.placement,
            metadata={"route": route.kind, "reason": route.reason},
        )]


@dataclass(slots=True)
class DeepReportRuntimeStatusAttentionProvider:
    """Sparsely inject the latest deep-report generation task status."""

    runtime_task_repo: "RuntimeTaskRepository | None"
    report_repo: "DeepReportRepository"
    emission_state: dict[str, Any]
    source: str = "deep_report_runtime_status"
    priority: int = 35
    placement: str = "after_history"
    active_periodic_interval: int = 5

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        if str(ctx.metadata.get("report_id") or "").strip():
            return []

        asks_status = is_deep_report_status_query(ctx.query)
        task = await self._latest_task(ctx.tenant_key)
        latest_report = await self._latest_report(ctx.tenant_key)

        if not task:
            if not asks_status:
                return []
            return [AttentionPacket(
                content=_format_no_task_notice(latest_report),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={"status": "not_found"},
            )]

        if not self._should_emit(ctx.tenant_key, task, asks_status=asks_status):
            return []

        return [AttentionPacket(
            content=_format_runtime_task_notice(task, latest_report),
            source=self.source,
            priority=self.priority,
            lifetime="one_turn",
            placement=self.placement,
            metadata={
                "task_id": str(task.get("task_id") or ""),
                "status": str(task.get("status") or ""),
                "emitted_by_status_query": asks_status,
            },
        )]

    async def _latest_task(self, tenant_key: str) -> dict[str, Any] | None:
        if self.runtime_task_repo is None:
            return None
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.DEEP_RESEARCH,
            )
        except Exception as exc:
            logger.warning("deep_report status fetch runtime task failed: tenant={} err={}", tenant_key, exc)
            return None

    async def _latest_report(self, tenant_key: str) -> dict[str, Any] | None:
        try:
            return await self.report_repo.find_latest(tenant_key)
        except Exception:
            return None

    def _should_emit(
        self,
        tenant_key: str,
        task: dict[str, Any],
        *,
        asks_status: bool,
    ) -> bool:
        key = f"{tenant_key}:{self.source}"
        status = _task_status(task)
        signature = _runtime_task_signature(task)
        previous = self.emission_state.get(f"{key}:signature")

        count = int(self.emission_state.get(f"{key}:seen_count") or 0) + 1
        self.emission_state[f"{key}:seen_count"] = count

        if previous != signature:
            self.emission_state[f"{key}:signature"] = signature
            self.emission_state[f"{key}:seen_count"] = 0
            return True

        if asks_status:
            return True

        if status in _REPORT_PENDING_STATUSES:
            interval = max(1, int(self.active_periodic_interval or 1))
            return count % interval == 0

        return False


def is_deep_report_status_query(query: str) -> bool:
    text = str(query or "")
    if not text:
        return False
    if "报告" not in text and "深度" not in text and "分析" not in text:
        return False
    return any(cue in text for cue in _STATUS_QUERY_CUES)


def _plain_document(content: str) -> str:
    return content.strip()


def _format_soul_document(content: str) -> str:
    return (
        "【用户沟通偏好 · SOUL.md】\n"
        "以下是该用户明确表达过的长期沟通偏好，本轮回复要遵守：\n\n"
        + content.strip()
    )


def _format_boundaries_document(content: str) -> str:
    return (
        "【用户红线 · BOUNDARIES.md】\n"
        "以下话题用户已明确拒绝，本轮不要主动提起：\n\n"
        + content.strip()
        + "\n\n如果她自己重新起头其中某条，可以接；不要绕回劝说。"
    )


def _format_deep_report_freshness(report: dict[str, Any]) -> str:
    raw = str(report.get("create_time") or report.get("update_time") or "").strip()
    if not raw:
        return (
            "当前已读取到一份可用的深度分析报告。"
            "如果用户问报告内容/解读，可以基于这份报告回答；"
            "如果用户问生成进度、刷新或重新生成，必须以运行任务状态或工具返回为准，"
            "不要把这份报告当成新任务完成。"
        )

    parsed: datetime | None = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(raw, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        return (
            f"当前可用深度分析报告生成时间：{raw}。"
            "如果用户问报告内容/解读，可以基于这份报告回答；"
            "如果用户问生成进度、刷新或重新生成，必须以运行任务状态或工具返回为准。"
        )

    days = (datetime.now().date() - parsed.date()).days
    if days <= 0:
        return (
            f"当前可用深度分析报告：今天生成（{raw}）。"
            "如果用户问报告内容/解读，可以基于这份报告回答；"
            "如果用户问生成进度、刷新或重新生成，必须以运行任务状态或工具返回为准，"
            "不要把这份报告当成新任务完成。"
        )

    freshness = "昨天生成" if days == 1 else f"{days}天前生成"
    return (
        f"当前可用深度分析报告：{freshness}（{raw}）。"
        "如果用户问报告内容/解读，可以说明这是历史报告并基于它回答；"
        "如果用户问今天最新状态、生成进度、刷新或重新生成，不要把这份历史报告说成当前新报告，"
        "请以运行任务状态或工具 gate 为准。"
    )


def _format_deep_report(report: dict[str, Any]) -> str:
    lines = ["## 当前可用深度分析报告"]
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

    for key in ("introText",):
        value = agent_o.get(key)
        if not _is_empty(value):
            merged[key] = value

    signal = _merge_dict(slow_o.get("signal"), agent_o.get("signal"))
    if not _is_empty(signal):
        merged["signal"] = signal

    skin_attr = _merge_dict(slow_o.get("skinAttribute"), agent_o.get("skinAttribute"))
    if not _is_empty(skin_attr):
        merged["skinAttribute"] = skin_attr

    return merged


def _merge_decode(*, slow: Any, deep: Any, agent: Any) -> dict[str, Any]:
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


def _merge_dim_list(primary: Any, secondary: Any, *, key: str) -> list[dict[str, Any]]:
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
        for src in (slow_idx, deep_idx, agent_idx):
            payload = src.get(name) or {}
            for k, v in payload.items():
                if not _is_empty(v):
                    combined[k] = v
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


def _format_no_task_notice(latest_report: dict[str, Any] | None) -> str:
    if latest_report:
        created = str(latest_report.get("create_time") or latest_report.get("update_time") or "").strip()
        return (
            "【深度分析报告状态】当前没有查到正在生成的深度分析报告任务。"
            f"系统里有一份历史报告{f'（生成时间：{created}）' if created else ''}；"
            "如果用户问的是进度，请说明当前没有新报告在跑；如果用户问报告内容，可以基于已注入的报告回答。"
        )
    return (
        "【深度分析报告状态】当前没有查到正在生成的深度分析报告任务，也没有可用报告。"
        "如果用户问进度，请说明现在没有正在生成的报告；如她想生成，需要先满足拍照/基础分析/画像条件。"
    )


def _format_runtime_task_notice(
    task: dict[str, Any],
    latest_report: dict[str, Any] | None,
) -> str:
    status = _task_status(task)
    updated_at = task.get("completed_at") or task.get("updated_at") or task.get("created_at") or "未知时间"
    latest_time = ""
    if latest_report:
        latest_time = str(latest_report.get("create_time") or latest_report.get("update_time") or "").strip()

    lines = [
        "## 深度分析报告生成任务状态",
        f"- 最近任务状态：{status or 'unknown'}",
        f"- 最近更新时间：{updated_at}",
    ]
    if latest_time:
        lines.append(f"- 当前可用的最近报告时间：{latest_time}")

    if status in _REPORT_PENDING_STATUSES:
        lines.append(
            "- 说明：新版深度分析报告仍在生成中。不要声称已经生成完成；可以告诉用户正在处理，预计需要几分钟。"
        )
    elif status == "succeeded":
        lines.append(
            "- 说明：最近一次深度分析报告生成已完成。用户问进度时，可以引导她去小程序「我的报告」页面查看，或直接基于已注入报告继续解读。"
        )
    elif status == "failed":
        err = str(task.get("last_error") or "").strip()
        if err:
            lines.append(f"- 失败原因：{err[:200]}")
        lines.append(
            "- 说明：最近一次报告生成失败。不要假装已生成；可以温和说明这次没有生成成功，并根据工具 gate/状态引导重试。"
        )
    else:
        lines.append("- 说明：按当前状态正常回答；不要编造不存在的新报告。")
    return "\n".join(lines)


def _task_status(task: dict[str, Any] | None) -> str:
    return normalize_status((task or {}).get("status"))


def _runtime_task_signature(task: dict[str, Any]) -> str:
    status = _task_status(task)
    task_id = str(task.get("task_id") or "")
    updated = str(task.get("completed_at") or task.get("updated_at") or task.get("created_at") or "")
    error = str(task.get("last_error") or "")
    return f"{task_id}:{status}:{updated}:{error[:120]}"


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
