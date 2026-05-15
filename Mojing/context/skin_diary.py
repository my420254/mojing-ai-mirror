"""Skin diary context and attention providers.

This module keeps the skin diary sub-agent assembly declarative: the sub-agent
declares provider groups, while providers own the domain-specific DB reads and
wording.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from simpleclaw.context.providers import (
    AttentionPacket,
    ContextBuildContext,
    ContextSection,
)

from Mojing.context import DocumentContextProvider, DocumentContextSpec
from Mojing.evidence import route_evidence_query
from Mojing.harness.readiness.base import normalize_status
from Mojing.runtime.task_types import MojingTaskType
from Mojing.subagent.skin_diary_postprocess import SKIN_DIARY_TODO_DOC
from Mojing.utils.skin_diary_time import resolve_skin_diary_generation_window

if TYPE_CHECKING:
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
    from Mojing.storage.skin_diary_result_repo import SkinDiaryResultRepository


_ACTIVE_GENERATION_STATUSES = {"queued", "running", "wait_external"}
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
    "肌肤日记",
    "日记",
)

_STATE_LABEL: dict[str, str] = {
    "concern": "需要关注",
    "fluctuating": "波动中",
    "stable": "稳定",
    "improving": "改善中",
    "excellent": "状态极佳",
}


def skin_diary_document_provider(document_repo) -> DocumentContextProvider:
    """Dynamic tenant documents used by the skin diary sub-agent."""

    return DocumentContextProvider(
        document_repo=document_repo,
        specs=[
            DocumentContextSpec("USER.md", _plain_document),
            DocumentContextSpec("SOUL.md", _format_soul_document),
            DocumentContextSpec("BOUNDARIES.md", _format_boundaries_document),
            DocumentContextSpec(SKIN_DIARY_TODO_DOC, _format_skin_diary_todo_document),
        ],
        source="skin_diary_documents",
    )


@dataclass(slots=True)
class SkinDiaryResultContextProvider:
    """Inject the latest skin diary result and same-day retained versions."""

    result_repo: "SkinDiaryResultRepository"
    runtime_task_repo: "RuntimeTaskRepository | None" = None
    source: str = "skin_diary_result"

    async def collect_dynamic_context(
        self,
        ctx: ContextBuildContext,
    ) -> list[ContextSection]:
        latest = await self.result_repo.get_latest(ctx.tenant_key)
        if not latest:
            return []

        latest_task = await self._latest_generation_task(ctx.tenant_key)
        generation_active = _task_status(latest_task) in _ACTIVE_GENERATION_STATUSES

        sections: list[str] = []
        freshness = _format_analysis_freshness(latest, generation_active=generation_active)
        if freshness:
            sections.append(freshness)
        sections.append(_format_analysis(latest, generation_active=generation_active))

        history_date = _resolve_history_date(latest)
        if history_date is not None:
            history = await self.result_repo.get_results_for_business_date(
                ctx.tenant_key,
                history_date,
            )
            if len(history) > 1:
                history_block = _format_analysis_history(history, generation_active=generation_active)
                if history_block:
                    sections.append(history_block)

        return [
            ContextSection(content=section, source=self.source)
            for section in sections
            if section and section.strip()
        ]

    async def _latest_generation_task(self, tenant_key: str) -> dict[str, Any] | None:
        if self.runtime_task_repo is None:
            return None
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.SKIN_DIARY_GENERATION,
            )
        except Exception:
            return None


@dataclass(slots=True)
class SkinDiaryImageUploadAttentionProvider:
    """Current-turn image reminder for the skin diary sub-agent."""

    source: str = "skin_diary_image_upload_state"
    priority: int = 10
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        if not bool(ctx.metadata.get("image_just_uploaded")):
            return []
        return [AttentionPacket(
            content=(
                "【本轮图片状态】用户本轮在肌肤日记会话上传了新图片。"
                "这是本轮新图，不是历史图，也不代表新版肌肤日记已经生成。"
                "如果用户是在复核、重拍、补拍或表达检测异议，请按检测异议流程处理："
                "优先直接看图复核重点区域，不要反复要求重拍。"
                "如果需要和原图/旧图对比，请调用 retrieve_evidence(route=historical_image)。"
            ),
            source=self.source,
            priority=self.priority,
            lifetime="one_turn",
            placement=self.placement,
        )]


@dataclass(slots=True)
class SkinDiaryEvidenceAttentionProvider:
    """Hint the skin diary agent to retrieve evidence only when needed."""

    source: str = "skin_diary_evidence_hint"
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
                "【需要补充历史图片证据】用户在询问之前/历史照片里的肤况。"
                "请先简短接住，然后调用 retrieve_evidence(route=historical_image)。"
                "工具返回历史图片后再基于图片回答；不要凭记忆判断，也不要把本轮新图说成历史图。"
            )
        else:
            content = (
                "【需要补充历史文字证据】用户在询问之前聊过、建议过或记录过的内容。"
                "请先简短接住，然后调用 retrieve_evidence(route=text_memory)。"
                "工具返回后结合召回内容回答；内容为空或不相关时要诚实说明。"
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
class SkinDiaryGenerationStatusAttentionProvider:
    """Sparsely inject the latest skin diary generation task status."""

    runtime_task_repo: "RuntimeTaskRepository | None"
    result_repo: "SkinDiaryResultRepository"
    emission_state: dict[str, Any]
    source: str = "skin_diary_generation_status"
    priority: int = 35
    placement: str = "after_history"
    active_periodic_interval: int = 5

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        asks_status = is_skin_diary_status_query(ctx.query)
        task = await self._latest_task(ctx.tenant_key)
        latest = await self._latest_result(ctx.tenant_key)

        if not task:
            if not asks_status:
                return []
            return [AttentionPacket(
                content=(
                    "【肌肤日记生成状态】当前没有查到最近的肌肤日记生成任务。"
                    "如果用户是在问生成进度，请说明目前没有正在生成的新版日记；"
                    "可以基于已注入的当前可用肌肤日记继续回答。"
                ),
                source=self.source,
                priority=self.priority,
                lifetime="one_turn",
                placement=self.placement,
                metadata={"status": "not_found"},
            )]

        if not self._should_emit(ctx.tenant_key, task, asks_status=asks_status):
            return []

        return [AttentionPacket(
            content=_format_generation_task_notice(task, latest),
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
        return await self.runtime_task_repo.find_latest_task_for(
            tenant_key=tenant_key,
            task_type=MojingTaskType.SKIN_DIARY_GENERATION,
        )

    async def _latest_result(self, tenant_key: str) -> dict[str, Any] | None:
        try:
            return await self.result_repo.get_latest(tenant_key)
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
        signature = _generation_task_signature(task)
        previous = self.emission_state.get(f"{key}:signature")

        count = int(self.emission_state.get(f"{key}:seen_count") or 0) + 1
        self.emission_state[f"{key}:seen_count"] = count

        if previous != signature:
            self.emission_state[f"{key}:signature"] = signature
            self.emission_state[f"{key}:seen_count"] = 0
            return True

        if asks_status:
            return True

        if status in _ACTIVE_GENERATION_STATUSES:
            interval = max(1, int(self.active_periodic_interval or 1))
            return count % interval == 0

        return False


def is_skin_diary_status_query(query: str) -> bool:
    text = str(query or "")
    if not text:
        return False
    if "日记" not in text and "肌肤" not in text and "生成" not in text:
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


def _format_skin_diary_todo_document(content: str) -> str:
    return (
        "## 用户皮肤任务（SKIN_DIARY_TODO.md）\n"
        f"{content.strip()}\n\n"
        "这些是用户已确认的皮肤护理/观察/复盘任务；优先用于承接安排，"
        "不要把它当作图片检测结论。"
    )


def _format_analysis(result: dict[str, Any], *, generation_active: bool = False) -> str:
    state = result.get("state", "")
    summary = result.get("summary", "")
    analyzed_at = result.get("analyzed_at", "")
    diary_date = result.get("diary_date", "")
    diary_slot = result.get("diary_slot", "")
    generation_reason = result.get("generation_reason", "")
    chips: list[dict] = result.get("chips") or []
    morning: list[dict] = result.get("morning_steps") or []
    evening: list[dict] = result.get("evening_steps") or []

    title = "## 当前可用肌肤日记分析（新版生成中）" if generation_active else "## 当前可用肌肤日记分析"
    lines = [title]
    if generation_active:
        lines.append("- 注入边界：这份是新版生成任务完成前的现有结果，不代表新版已经生成完成。")
    if analyzed_at:
        lines.append(f"- 生成时间：{analyzed_at}")
    if diary_date:
        slot_text = {
            "morning": "晨间",
            "evening": "晚间",
            "midday": "午间补生成",
            "manual": "手动生成",
        }.get(str(diary_slot), str(diary_slot) or "未标注")
        lines.append(f"- 归属日记：{diary_date} {slot_text}")
    if generation_reason:
        lines.append(f"- 推导生成窗口：{generation_reason}")
    label = _STATE_LABEL.get(state, state)
    lines.append(f"- 皮肤状态：{label}")
    if summary:
        lines.append(f"- 总结：{summary}")

    if chips:
        lines.append("\n### 关注点")
        for chip in chips[:5]:
            label_str = chip.get("label", "")
            is_new = chip.get("isNew", False)
            analysis = chip.get("analysis", "")
            suggestion = chip.get("suggestion", "")
            new_tag = "（新发现）" if is_new else ""
            lines.append(f"- **{label_str}**{new_tag}")
            if analysis:
                lines.append(f"  - 分析：{analysis}")
            if suggestion:
                lines.append(f"  - 建议：{suggestion}")

    def _fmt_steps(steps: list[dict], title: str) -> None:
        if not steps:
            return
        lines.append(f"\n### {title}")
        for step in steps[:4]:
            t = step.get("title", "")
            usage = step.get("usage", "")
            effect = step.get("effect", "")
            lines.append(f"{step.get('order', '')}. **{t}**：{usage} - {effect}")

    _fmt_steps(morning, "晨间护肤步骤")
    _fmt_steps(evening, "晚间护肤步骤")

    return "\n".join(lines)


def _format_analysis_history(results: list[dict[str, Any]], *, generation_active: bool = False) -> str:
    if not results:
        return ""

    lines = ["## 今日/业务日期已保留的肌肤日记"]
    for idx, result in enumerate(results[:10], start=1):
        diary_date = result.get("diary_date") or "未标注日期"
        diary_slot = result.get("diary_slot") or "未标注时段"
        analyzed_at = result.get("analyzed_at") or "未知时间"
        summary = result.get("summary") or "暂无摘要"
        lines.append(f"{idx}. {diary_date} {diary_slot}｜{analyzed_at}｜{summary}")
    if generation_active:
        lines.append(
            "当前有新版肌肤日记生成任务在进行；这里列出的是已经存在的历史/现有日记，"
            "不要把它们说成新版已完成。用户问进度时以生成任务状态为准。"
        )
    else:
        lines.append(
            "如果用户只是要求再看/再生成今日肌肤日记，必须先把这里已有的历史日记推送给她；"
            "只有当用户看完后明确表示不满意、刷新、重新生成、再来一版时，才调用 generate_skin_diary。"
        )
    return "\n".join(lines)


def _format_analysis_freshness(result: dict[str, Any], *, generation_active: bool = False) -> str:
    analyzed_at_raw = str(result.get("analyzed_at") or "").strip()
    if generation_active:
        base = "当前有新版肌肤日记生成任务正在进行；下面注入的是生成完成前已经存在的肌肤日记结果，不代表新版已完成。"
        if analyzed_at_raw:
            return f"{base}现有结果生成时间：{analyzed_at_raw}。用户问进度时必须以生成任务状态为准。"
        return f"{base}用户问进度时必须以生成任务状态为准。"

    if not analyzed_at_raw:
        return ""

    parsed: datetime | None = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(analyzed_at_raw, fmt)
            break
        except ValueError:
            continue

    if parsed is None:
        return (
            f"当前可用肌肤分析生成时间：{analyzed_at_raw}。"
            "如果用户问日记内容/护理步骤，可以基于这份分析回答；如用户明确要最新判断，可考虑刷新一次分析。"
        )

    delta_days = (datetime.now().date() - parsed.date()).days
    if delta_days <= 0:
        return (
            f"当前可用肌肤分析：今天生成（{analyzed_at_raw}）。"
            "如果用户只是想解读当前结果，可以直接基于这份分析继续聊。"
        )

    freshness = "昨天生成" if delta_days == 1 else f"{delta_days}天前生成"
    return (
        f"当前可用肌肤分析：{freshness}（{analyzed_at_raw}）。"
        "如果用户问日记内容/护理步骤，可以说明这是历史分析并基于它回答；"
        "如果用户希望了解最新皮肤状态、或分析结论和她现在描述明显不一致，"
        "请主动引导用户去小程序拍一张最新皮肤照，新分析完成后再继续聊。"
    )


def _format_generation_task_notice(
    task: dict[str, Any],
    latest: dict[str, Any] | None,
) -> str:
    status = _task_status(task)
    updated_at = task.get("completed_at") or task.get("updated_at") or task.get("created_at") or "未知时间"
    latest_time = ""
    if latest:
        latest_time = str(latest.get("create_time") or latest.get("analyzed_at") or "").strip()

    lines = [
        "## 肌肤日记生成任务状态",
        f"- 最近任务状态：{status or 'unknown'}",
        f"- 最近更新时间：{updated_at}",
    ]
    if latest_time:
        lines.append(f"- 当前注入的现有肌肤日记时间：{latest_time}")

    if status in _ACTIVE_GENERATION_STATUSES:
        lines.append(
            "- 说明：新版肌肤日记仍在生成中。不要声称已经生成完成；可以告诉用户正在处理，先继续聊当前关注。"
        )
    elif status == "succeeded":
        lines.append(
            "- 说明：最近一次新版肌肤日记生成已完成，系统已向前端发送 skin_diary_generated 事件。"
            "前端可能会等当前输出结束后再展示卡片；不要断言用户已经看到卡片。"
        )
    elif status == "failed":
        err = str(task.get("last_error") or "").strip()
        if err:
            lines.append(f"- 失败原因：{err[:200]}")
        lines.append("- 说明：最近一次生成失败。不要假装已生成；可以温和说明稍后重试或先基于现有日记沟通。")
    return "\n".join(lines)


def _resolve_history_date(latest: dict[str, Any]):
    history_date_raw = latest.get("diary_date")
    if history_date_raw:
        try:
            return datetime.strptime(str(history_date_raw), "%Y-%m-%d").date()
        except ValueError:
            return None
    return resolve_skin_diary_generation_window().business_date


def _task_status(task: dict[str, Any] | None) -> str:
    return normalize_status((task or {}).get("status"))


def _generation_task_signature(task: dict[str, Any]) -> str:
    status = _task_status(task)
    task_id = str(task.get("task_id") or "")
    updated = str(task.get("completed_at") or task.get("updated_at") or task.get("created_at") or "")
    error = str(task.get("last_error") or "")
    return f"{task_id}:{status}:{updated}:{error[:120]}"
