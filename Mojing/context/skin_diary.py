"""Skin diary context and attention providers.

This module keeps the skin diary sub-agent assembly declarative: the sub-agent
declares provider groups, while providers own the domain-specific DB reads and
wording.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from simpleclaw.context.providers import (
    AttentionPacket,
    ContextBuildContext,
    ContextSection,
)

from Mojing.context import DocumentContextProvider, DocumentContextSpec
from Mojing.harness.readiness.base import normalize_status
from Mojing.runtime.task_types import MojingTaskType
from Mojing.subagent.skin_diary_postprocess import SKIN_DIARY_TODO_DOC

if TYPE_CHECKING:
    from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
    from Mojing.storage.skin_diary_result_repo import SkinDiaryResultRepository


_ACTIVE_GENERATION_STATUSES = {"queued", "running", "wait_external"}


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
    """Inject only the latest skin diary result as lightweight dynamic context."""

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

        content = _format_analysis(latest, generation_active=generation_active)
        if not content.strip():
            return []
        return [ContextSection(content=content, source=self.source)]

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
                "【本轮图片状态】用户本轮上传了新图。"
                "先把它当作本轮复核图，不要当作历史图，也不要当作新版肌肤日记已经生成。"
                "如果需要和旧图对比，再调用 retrieve_evidence(route=historical_image)。"
            ),
            source=self.source,
            priority=self.priority,
            lifetime="one_turn",
            placement=self.placement,
        )]


@dataclass(slots=True)
class SkinDiaryHandoffContractAttentionProvider:
    """Translate structured handoff contracts into one-turn execution attention."""

    source: str = "skin_diary_handoff_contract"
    priority: int = 85
    placement: str = "before_last_user"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        contract = ctx.metadata.get("handoff_contract")
        if not isinstance(contract, dict) or not contract:
            return []
        if str(contract.get("kind") or "").strip() != "skin_diary":
            return []

        required_tool = str(contract.get("required_tool") or "").strip()
        if required_tool != "generate_skin_diary":
            return []

        intent = str(contract.get("intent") or "").strip() or "generate_or_refresh"
        show_existing_first = bool(contract.get("show_existing_first"))
        forbid_claiming = bool(contract.get("forbid_claiming_completion_without_tool"))

        content = (
            "【当前 handoff 执行要求】这是一条来自主 Agent 的结构化派发，不是普通用户闲聊。"
            f"当前意图是 {intent}。"
            "本轮优先目标：直接调用 `generate_skin_diary`。"
        )
        if not show_existing_first:
            content += "不要先展示已有肌肤日记。"
        content += "不要直接输出完整护理建议。"
        if forbid_claiming:
            content += "在未调用 `generate_skin_diary` 前，不要说新版肌肤日记已经进入生成队列，也不要说已经把新版卡片推给用户。"
        content += "只有当工具返回 deferred/deduped/failed 时，才根据工具反馈自然回复。"

        return [AttentionPacket(
            content=content,
            source=self.source,
            priority=self.priority,
            lifetime="one_turn",
            placement=self.placement,
            metadata={
                "intent": intent,
                "required_tool": required_tool,
            },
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
        task = await self._latest_task(ctx.tenant_key)
        latest = await self._latest_result(ctx.tenant_key)

        if not task:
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

        if not self._should_emit(ctx.tenant_key, task):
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

        if status in _ACTIVE_GENERATION_STATUSES:
            interval = max(1, int(self.active_periodic_interval or 1))
            return count % interval == 0

        return False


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
    summary = result.get("summary", "")
    analyzed_at = result.get("analyzed_at", "")
    diary_date = result.get("diary_date", "")
    diary_slot = result.get("diary_slot", "")
    generation_reason = result.get("generation_reason", "")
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
    if summary:
        lines.append(f"- 总结：{summary}")

    if generation_active:
        return "\n".join(lines)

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
def _task_status(task: dict[str, Any] | None) -> str:
    return normalize_status((task or {}).get("status"))


def _generation_task_signature(task: dict[str, Any]) -> str:
    status = _task_status(task)
    task_id = str(task.get("task_id") or "")
    updated = str(task.get("completed_at") or task.get("updated_at") or task.get("created_at") or "")
    error = str(task.get("last_error") or "")
    return f"{task_id}:{status}:{updated}:{error[:120]}"
