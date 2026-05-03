"""Mojing before-tool gates."""

from __future__ import annotations

from simpleclaw.harness.lifecycle import ToolGateDecision, ToolInvocationContext

from Mojing.harness.readiness import CapabilityDecision, CapabilityReadinessService

_DEEP_REPORT_TOOLS = {"deep_report_chat", "deep_research"}
_DEDUPED_REASONS = {"deep_report_running", "image_analysis_running"}


class DeepReportGate:
    """Gate deep report delegation/generation behind readiness checks."""

    def __init__(self, readiness: CapabilityReadinessService) -> None:
        self._readiness = readiness

    async def before_tool(self, ctx: ToolInvocationContext) -> ToolGateDecision | None:
        if ctx.tool_name not in _DEEP_REPORT_TOOLS:
            return None
        tenant_key = str(ctx.tenant_key or ctx.metadata.get("tenant_key") or "").strip()
        decision = await self._readiness.check_deep_report(tenant_key)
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
