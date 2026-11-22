"""Mojing 工具执行前置门禁（Before-Tool Gates）与生命周期拦截逻辑。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from Mojing.harness.readiness import (
    CapabilityDecision,
    DeepReportReadiness,
    ImageAnalysisReadiness,
    SkinDiaryGenerationReadiness,
)
from Mojing.harness.readiness.base import parse_time
from Mojing.tools.base import compute_tool_call_fingerprint
from Mojing.utils.skin_diary_time import to_beijing_time


@dataclass(slots=True)
class ToolInvocationContext:
    """传递给工具执行前置门禁钩子的单次调用上下文。"""

    call: Any = None
    tool: Any | None = None
    tool_name: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    available_tools: list[str] = field(default_factory=list)
    agent_name: str | None = None
    tenant_key: str | None = None
    session_key: str | None = None
    origin_session_key: str | None = None
    user_message: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ToolGateDecision:
    """前置门禁校验后返回的放行或拦截决策结果。"""

    allowed: bool
    action: str = "allowed"
    reason: str = ""
    phase: str = ""
    message_focus: str = ""
    facts: dict[str, Any] = field(default_factory=dict)
    ok: bool = True

    @classmethod
    def allow(cls) -> ToolGateDecision:
        return cls(allowed=True)

    @classmethod
    def deny(
        cls,
        *,
        action: str = "deferred",
        reason: str = "",
        phase: str = "",
        message_focus: str = "",
        facts: dict[str, Any] | None = None,
        ok: bool = True,
    ) -> ToolGateDecision:
        return cls(
            allowed=False,
            action=action,
            reason=reason,
            phase=phase,
            message_focus=message_focus,
            facts=dict(facts or {}),
            ok=ok,
        )

    def to_payload(self, tool_name: str = "") -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": self.ok,
            "action": self.action,
            "reason": self.reason,
            "phase": self.phase,
            "message_focus": self.message_focus,
        }
        if tool_name:
            payload["tool"] = tool_name
        if self.facts:
            payload.update(self.facts)
        return payload


class ToolLifecycle:
    """按注册顺序依次执行所有工具前置门禁钩子的生命周期调度器。"""

    def __init__(self, before_tool_hooks: list[Any] | None = None) -> None:
        self._before_tool_hooks = list(before_tool_hooks or [])

    @property
    def before_tool_hooks(self) -> list[Any]:
        return list(self._before_tool_hooks)

    def add_before_tool_hook(self, hook: Any) -> None:
        self._before_tool_hooks.append(hook)

    def reset_turn(self, session_key: str) -> None:
        """在对话回合开始时重置有状态门禁钩子（如单轮重复调用记录）。"""
        for hook in self._before_tool_hooks:
            reset_fn = getattr(hook, "reset_turn", None)
            if callable(reset_fn):
                reset_fn(session_key)

    async def before_tool(self, ctx: ToolInvocationContext) -> ToolGateDecision | None:
        for hook in self._before_tool_hooks:
            decision = await hook.before_tool(ctx)
            if decision is None:
                continue
            if not decision.allowed:
                return decision
        return None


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
    """测肤图像分析前置门禁：提交新测肤前拦截重复或活跃中的任务。"""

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
    """深度报告前置门禁：校验子智能体移交与外部生成提交的就绪前提（含当日防重）。"""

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
        if decision.allowed and _same_day_report_blocks_generation(ctx, decision.facts):
            return ToolGateDecision.deny(
                action="deferred",
                reason="deep_report_already_today",
                phase="already_available",
                message_focus=(
                    "今天已经有一份深度报告。请打开已有报告继续解释；"
                    "只有用户明确说重新生成、再来一版或刷新时，才可以再生成一次。"
                    "不要说已经开始生成新报告。"
                ),
                facts={"capability": "deep_report"},
            )
        if decision.allowed:
            return None
        return _to_gate_decision(decision)


class SkinDiaryGenerationGate:
    """肌肤日记生成前置门禁：确保满足测肤/自拍等客观前提后再放行。"""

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


_REGENERATE_MARKERS = ("重新生成", "再生成", "再来一版", "刷新")


def _same_day_report_blocks_generation(
    ctx: ToolInvocationContext, facts: dict[str, Any]
) -> bool:
    if not _is_deep_report_generation(ctx) or _explicit_regenerate(ctx):
        return False
    reported_at = parse_time((facts or {}).get("latest_deep_report_at"))
    if reported_at is None:
        return False
    return to_beijing_time(reported_at).date() == to_beijing_time().date()


def _is_deep_report_generation(ctx: ToolInvocationContext) -> bool:
    if ctx.tool_name == "deep_research":
        return True
    if ctx.tool_name != "deep_report_chat":
        return False
    return str((ctx.params or {}).get("intent") or "") == "handoff"


def _explicit_regenerate(ctx: ToolInvocationContext) -> bool:
    parts = [str(ctx.user_message or "")]
    for value in (ctx.params or {}).values():
        parts.append(str(value or ""))
    text = " ".join(parts)
    return any(marker in text for marker in _REGENERATE_MARKERS)


def _is_deduped_decision(decision: CapabilityDecision) -> bool:
    if decision.reason == "image_analysis_running":
        return decision.capability == "image_analysis"
    return decision.reason in _DEDUPED_REASONS


class TurnDuplicateToolCallGate:
    """接入 ``ToolLifecycle`` 的单轮重复与死循环工具调用拦截钩子。

    在单回合或会话窗口内跟踪 ``(session_key, tool_name, canonical_params)`` 指纹，
    当检测到同一参数重复调用超限或 A-B-A-B 往复振荡循环时，返回
    ``ToolGateDecision.deny(action="deduped", ...)`` 或 ``blocked`` 予以拦截。
    """

    def __init__(
        self, *, duplicate_threshold: int = 2, max_calls_per_turn: int = 8
    ) -> None:
        self.duplicate_threshold = max(2, duplicate_threshold)
        self.max_calls_per_turn = max(1, max_calls_per_turn)
        self._turn_history: dict[str, list[str]] = {}
        self._last_turn_id: dict[str, str] = {}

    def reset_turn(self, session_key: str) -> None:
        self._turn_history.pop(session_key, None)
        self._last_turn_id.pop(session_key, None)

    async def before_tool(self, ctx: ToolInvocationContext) -> ToolGateDecision | None:
        scope = str(ctx.session_key or ctx.tenant_key or "__default__")
        metadata = ctx.metadata if isinstance(ctx.metadata, dict) else {}
        turn_id = str(
            metadata.get("message_id") or metadata.get("turn_id") or ""
        ).strip()
        if turn_id and self._last_turn_id.get(scope) != turn_id:
            self._turn_history[scope] = []
            self._last_turn_id[scope] = turn_id
        fp = compute_tool_call_fingerprint(ctx.tool_name, ctx.params)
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
                ok=False,
            )

        if len(history) >= 3:
            window = history[-3:] + [fp]
            if (
                window[0] == window[2]
                and window[1] == window[3]
                and window[0] != window[1]
            ):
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

