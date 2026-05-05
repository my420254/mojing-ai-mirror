"""Mojing before-tool gates."""

from __future__ import annotations

from loguru import logger

from simpleclaw.harness.lifecycle import ToolGateDecision, ToolInvocationContext

from Mojing.harness.readiness import (
    CapabilityDecision,
    DeepReportReadiness,
    HistoricalImageReadiness,
    SkinDiaryGenerationReadiness,
)

_DEEP_REPORT_TOOLS = {"deep_report_chat", "deep_research"}
_DEDUPED_REASONS = {
    "deep_report_running",
    "image_analysis_running",
    "skin_diary_generation_running",
}
_HISTORY_IMAGE_TOOL = "fetch_latest_image"
_SKIN_DIARY_GENERATION_TOOL = "generate_skin_diary"


class DeepReportGate:
    """Gate deep report delegation/generation behind readiness checks."""

    def __init__(self, readiness: DeepReportReadiness) -> None:
        self._readiness = readiness

    async def before_tool(self, ctx: ToolInvocationContext) -> ToolGateDecision | None:
        if ctx.tool_name not in _DEEP_REPORT_TOOLS:
            return None
        tenant_key = str(ctx.tenant_key or ctx.metadata.get("tenant_key") or "").strip()
        decision = await self._readiness.check_deep_report(tenant_key)
        if decision.allowed:
            return None
        return _to_gate_decision(decision)


class HistoricalImageGate:
    """Gate historical image fetches behind objective availability checks."""

    def __init__(self, readiness: HistoricalImageReadiness) -> None:
        self._readiness = readiness

    async def before_tool(self, ctx: ToolInvocationContext) -> ToolGateDecision | None:
        if ctx.tool_name != _HISTORY_IMAGE_TOOL:
            return None

        tenant_key = str(ctx.tenant_key or ctx.metadata.get("tenant_key") or "").strip()
        media = ctx.metadata.get("media")
        exclude_refs = [str(ref).strip() for ref in (media or []) if str(ref or "").strip()]
        try:
            decision = await self._readiness.check_historical_image(
                tenant_key,
                exclude_refs=exclude_refs,
            )
        except Exception as exc:
            logger.warning("historical image gate lookup failed: tenant={} err={}", tenant_key, exc)
            return None
        if decision.allowed:
            return None
        return _to_gate_decision(decision)


class SkinDiaryGenerationGate:
    """Gate skin diary generation behind objective readiness checks."""

    def __init__(self, readiness: SkinDiaryGenerationReadiness) -> None:
        self._readiness = readiness

    async def before_tool(self, ctx: ToolInvocationContext) -> ToolGateDecision | None:
        if ctx.tool_name != _SKIN_DIARY_GENERATION_TOOL:
            return None
        tenant_key = str(ctx.tenant_key or ctx.metadata.get("tenant_key") or "").strip()
        decision = await self._readiness.check_generate_skin_diary(
            tenant_key,
            generation_input=ctx.params,
        )
        if decision.allowed:
            return None
        return _to_gate_decision(decision)


def _to_gate_decision(decision: CapabilityDecision) -> ToolGateDecision:
    action = "deduped" if decision.reason in _DEDUPED_REASONS else "deferred"
    facts = dict(decision.facts)
    facts["capability"] = decision.capability
    return ToolGateDecision.deny(
        action=action,
        reason=decision.reason,
        phase=decision.phase,
        message_focus=decision.message_focus,
        facts=facts,
        ok=True,
    )
