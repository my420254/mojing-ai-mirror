"""肌肤日记 handoff 路由事实的异步状态注入 provider。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from simpleclaw.context.providers import AttentionPacket, ContextBuildContext

from Mojing.harness.readiness.base import normalize_status
from Mojing.runtime.task_types import MojingTaskType


@dataclass(slots=True)
class SkinDiaryHandoffRuntimeTaskAttentionProvider:
    """Inject concise route facts after image analysis completes."""

    runtime_task_repo: Any
    action_usage_repo: Any
    emission_state: dict[str, Any]
    source: str = "skin_diary_runtime_task"
    priority: int = 19
    placement: str = "after_history"

    async def collect_attention(
        self,
        ctx: ContextBuildContext,
    ) -> list[AttentionPacket]:
        tenant_key = str(ctx.tenant_key or "").strip()
        if not tenant_key:
            return []

        latest = await self._latest_image_analysis_task(tenant_key)
        if not latest:
            self._clear_state(tenant_key)
            return []

        status = normalize_status(latest.get("status"))
        if status != "succeeded":
            self._clear_state(tenant_key)
            return []

        counts = await self._handoff_counts(tenant_key)
        submitted_count = int(counts.get("submitted_count") or 0)
        signature = ":".join([
            str(latest.get("task_id") or ""),
            status,
            str(latest.get("completed_at") or latest.get("updated_at") or ""),
            str(submitted_count),
        ])

        if not self._should_emit(
            tenant_key,
            signature=signature,
        ):
            return []

        return [AttentionPacket(
            content=_build_skin_diary_route_fact(submitted_count=submitted_count),
            source=self.source,
            priority=self.priority,
            lifetime="one_turn",
            placement=self.placement,
            metadata={
                "task_id": str(latest.get("task_id") or ""),
                "status": status,
                "submitted_count": submitted_count,
            },
        )]

    async def _latest_image_analysis_task(self, tenant_key: str) -> dict[str, Any] | None:
        try:
            return await self.runtime_task_repo.find_latest_task_for(
                tenant_key=tenant_key,
                task_type=MojingTaskType.IMAGE_ANALYSIS,
            )
        except Exception:
            return None

    async def _handoff_counts(self, tenant_key: str) -> dict[str, int]:
        try:
            return await self.action_usage_repo.get_counts(tenant_key, "skin_diary.handoff")
        except Exception:
            return {
                "submitted_count": 0,
                "succeeded_count": 0,
                "failed_count": 0,
            }

    def _should_emit(self, tenant_key: str, *, signature: str) -> bool:
        key = f"{tenant_key}:{self.source}:signature"
        previous = self.emission_state.get(key)
        if previous != signature:
            self.emission_state[key] = signature
            return True
        return False

    def _clear_state(self, tenant_key: str) -> None:
        self.emission_state.pop(f"{tenant_key}:{self.source}:signature", None)


def _build_skin_diary_route_fact(*, submitted_count: int) -> str:
    if submitted_count <= 0:
        return (
            "【肌肤日记路由事实】最近一次图片分析任务已完成。"
            "当前是第一次使用肌肤日记（skin_diary.handoff.submitted_count=0）。"
            "如果当前对话进入今日护理、护理方向、完整步骤、生成今日计划，或用户确认“好的/要/帮我生成”等首次肌肤日记语境，"
            "优先使用 `skin_diary.first_entry`；不要先询问是否进入肌肤日记，直接进入 handoff。"
        )
    return (
        "【肌肤日记路由事实】最近一次图片分析任务已完成。"
        f"用户已使用过肌肤日记（skin_diary.handoff.submitted_count={submitted_count}）。"
        "如果当前对话进入肌肤日记相关语境，优先使用 `skin_diary.offer_refresh`；"
        "先询问是否需要更新或刷新肌肤日记。"
    )
