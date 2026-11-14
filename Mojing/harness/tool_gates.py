"""Mojing before-tool gates."""

from __future__ import annotations

from typing import Any

from simpleclaw.core.loop import compute_tool_call_fingerprint
from simpleclaw.harness.lifecycle import ToolGateDecision, ToolInvocationContext

from Mojing.harness.readiness import (
    CapabilityDecision,
    DeepReportReadiness,
    ImageAnalysisReadiness,
    SkinDiaryGenerationReadiness,
)

_IMAGE_ANALYSIS_TOOL = "analyze_image"
_DEEP_REPORT_TOOLS = {"deep_report_chat", "deep_research"}
_DEDUPED_REASONS = {
    "deep_report_running",
    "image_analysis_running",
    "skin_diary_generation_running",
}
_SKIN_DIARY_GENERATION_TOOL = "generate_skin_diary"
_SKIN_DIARY_HANDOFF_TOOL = "notify_skin_diary_chat"


class ImageAnalysisGate:
    """Gate image analysis submission behind active task checks."""

    def __init__(self, readiness: ImageAnalysisReadiness) -> None:
        self._readiness = readiness

    async def before_tool(self, ctx: ToolInvocationContext) -> ToolGateDecision | None:
        if ctx.tool_name != _IMAGE_ANALYSIS_TOOL:
            return None
        tenant_key = str(ctx.tenant_key or ctx.metadata.get("tenant_key") or "").strip()
        decision = await self._readiness.check_analyze_image_submission(tenant_key)
        if decision.allowed:
            return None
        return _to_gate_decision(decision)


class DeepReportGate:
    """Gate deep report delegation/generation behind readiness checks."""

    def __init__(self, readiness: DeepReportReadiness) -> None:
        self._readiness = readiness

    async def before_tool(self, ctx: ToolInvocationContext) -> ToolGateDecision | None:
        if ctx.tool_name not in _DEEP_REPORT_TOOLS:
            return None
        tenant_key = str(ctx.tenant_key or ctx.metadata.get("tenant_key") or "").strip()
        if ctx.tool_name == "deep_research":
            decision = await self._readiness.check_deep_research_generation(tenant_key)
        else:
            decision = await self._readiness.check_deep_report_handoff(tenant_key)
        if decision.allowed:
            return None
        return _to_gate_decision(decision)


class SkinDiaryGenerationGate:
    """Gate skin diary generation behind objective readiness checks."""

    def __init__(self, readiness: SkinDiaryGenerationReadiness) -> None:
        self._readiness = readiness

    async def before_tool(self, ctx: ToolInvocationContext) -> ToolGateDecision | None:
        if ctx.tool_name == _SKIN_DIARY_HANDOFF_TOOL:
            intent = str(ctx.params.get("intent") or "chat").strip()
            if intent != "handoff":
                return None
        elif ctx.tool_name != _SKIN_DIARY_GENERATION_TOOL:
            return None
        tenant_key = str(ctx.tenant_key or ctx.metadata.get("tenant_key") or "").strip()
        if ctx.tool_name == _SKIN_DIARY_HANDOFF_TOOL:
            decision = await self._readiness.check_skin_diary_handoff(tenant_key)
        else:
            decision = await self._readiness.check_generate_skin_diary(
                tenant_key,
                generation_input=ctx.params,
            )
        if decision.allowed:
            return None
        return _to_gate_decision(decision)


def _to_gate_decision(decision: CapabilityDecision) -> ToolGateDecision:
    action = "deduped" if _is_deduped_decision(decision) else "deferred"
    return ToolGateDecision.deny(
        action=action,
        reason=decision.reason,
        phase=decision.phase,
        message_focus=decision.message_focus,
        facts={"capability": decision.capability},
        ok=True,
    )


def _is_deduped_decision(decision: CapabilityDecision) -> bool:
    if decision.reason == "image_analysis_running":
        return decision.capability == "image_analysis"
    return decision.reason in _DEDUPED_REASONS


class TurnDuplicateToolCallGate:
    """Native `BeforeToolHook` for `simpleclaw.harness.lifecycle.ToolLifecycle`.

    Tracks `(session_key, tool_name, canonical_params)` within a turn/session window
    and blocks duplicate identical tool calls or A-B-A-B ping-pong oscillation
    using `ToolGateDecision.deny(action="deduped", ok=True)`.
    """

    def __init__(self, *, duplicate_threshold: int = 2, max_calls_per_turn: int = 8) -> None:
        self.duplicate_threshold = max(2, duplicate_threshold)
        self.max_calls_per_turn = max(1, max_calls_per_turn)
        self._turn_history: dict[str, list[str]] = {}

    def reset_turn(self, session_key: str) -> None:
        self._turn_history.pop(session_key, None)

    @staticmethod
    def _fingerprint(tool_name: str, params: dict[str, Any]) -> str:
        return f"{tool_name}:{compute_tool_call_fingerprint(tool_name, params)[:16]}"

    async def before_tool(self, ctx: ToolInvocationContext) -> ToolGateDecision | None:
        scope = str(ctx.session_key or ctx.tenant_key or "__default__")
        fp = self._fingerprint(ctx.tool_name, ctx.params)
        history = self._turn_history.setdefault(scope, [])

        if len(history) + 1 > self.max_calls_per_turn:
            return ToolGateDecision.deny(
                action="blocked",
                reason="turn_max_tool_calls_exceeded",
                phase="loop_guard",
                message_focus="已达到单轮工具调用最大次数上限，请直接根据已有工具结果回复用户。",
                facts={"max_calls_per_turn": self.max_calls_per_turn},
                ok=True,
            )

        dup_count = sum(1 for item in history if item == fp) + 1
        if dup_count >= self.duplicate_threshold:
            return ToolGateDecision.deny(
                action="deduped",
                reason="duplicate_tool_invocation_in_turn",
                phase="loop_guard",
                message_focus=(
                    f"工具 `{ctx.tool_name}` 已使用相同参数执行过，"
                    "请勿重复调用，直接根据上一次返回的结果继续回答。"
                ),
                facts={"duplicate_count": dup_count, "fingerprint": fp},
                ok=True,
            )

        if len(history) >= 3:
            window = history[-3:] + [fp]
            if window[0] == window[2] and window[1] == window[3] and window[0] != window[1]:
                return ToolGateDecision.deny(
                    action="blocked",
                    reason="ping_pong_tool_oscillation",
                    phase="loop_guard",
                    message_focus="检测到工具调用出现往复振荡循环，请停止调用工具并直接向用户总结当前进展。",
                    facts={"window": window},
                    ok=True,
                )

        history.append(fp)
        return None
