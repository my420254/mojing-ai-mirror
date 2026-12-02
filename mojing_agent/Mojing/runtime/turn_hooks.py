from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from Mojing.context.types import ContextSection

_ACUTE_MEDICAL_KEYWORDS: tuple[str, ...] = (
    "流脓",
    "渗液",
    "水疱",
    "破溃",
    "大面积红肿",
    "眼周肿胀",
    "呼吸困难",
)

_ACUTE_MEDICAL_REDLINE_PROMPT = (
    "【急性重度症状安全红线】用户描述疑似急性重度皮肤病变/感染或过敏急症。"
    "第一句必须立即叫停所有功能性护肤品，并明确建议立即前往皮肤科就诊；"
    "严禁推荐任何处方药、激素药膏或替代护肤方案。"
)

_CLOSING_GUARDRAIL_PROMPT = (
    "【系统收尾指令】已达到本轮工具调用步数上限，请立即基于已有信息用自然语言温和收尾并回答用户，"
    "不要再调用任何工具。"
)

_TOKEN_BUDGET_GUARDRAIL_PROMPT = (
    "【系统预算指令】本轮上下文预算已达上限，请停止派发新的增量后台任务，直接总结已有结果回答用户。"
)

_CN_ID_CARD_PAT = re.compile(
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)
_BANK_CARD_PAT = re.compile(
    r"(?<!\d)(?:\d{16,19}|\d{4}[-\s]\d{4}[-\s]\d{4}[-\s]\d{4})(?!\d)"
)
_CN_PHONE_PAT = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_EMAIL_PAT = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


@dataclass(slots=True)
class TurnHookContext:
    """单轮对话钩子共享上下文，供 MojingSessionLoop 周边防护与观测钩子统一读写。"""

    message: str
    iteration: int
    max_iterations: int
    is_closing_step: bool = False
    over_turn_budget: bool = False
    session_key: str = ""
    tenant_key: str = ""
    dynamic_sections: list[ContextSection] = field(default_factory=list)
    context_metadata: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, int] = field(default_factory=dict)


@runtime_checkable
class TurnHook(Protocol):
    """自研回合拦截器协议（对应采枢 Middleware 的轻量无框架版本）。"""

    def before_iteration(self, ctx: TurnHookContext) -> None:
        """在每轮装配上下文前执行，可向 ctx.dynamic_sections 追加防护指令。"""

    def before_model(self, ctx: TurnHookContext, messages: list[Any]) -> list[Any]:
        """在调用外部 LLM 前执行，可对出域消息列表做脱敏或裁剪。"""

    def after_turn(self, ctx: TurnHookContext) -> None:
        """在整轮对话结束（正常结束或达到上限）后执行收尾/观测回调。"""


class BaseTurnHook:
    """TurnHook 默认空实现基类，子类只需覆写关心的生命周期方法。"""

    def before_iteration(self, ctx: TurnHookContext) -> None:
        del ctx

    def before_model(self, ctx: TurnHookContext, messages: list[Any]) -> list[Any]:
        del ctx
        return messages

    def after_turn(self, ctx: TurnHookContext) -> None:
        del ctx


class AcuteMedicalRedlineHook(BaseTurnHook):
    """确定性医疗红线防护栏：命中急性重度症状词时注入强制就医指令。"""

    def __init__(self, keywords: tuple[str, ...] = _ACUTE_MEDICAL_KEYWORDS) -> None:
        self.keywords = keywords

    def before_iteration(self, ctx: TurnHookContext) -> None:
        if any(kw in ctx.message for kw in self.keywords):
            ctx.dynamic_sections.append(
                ContextSection(
                    content=_ACUTE_MEDICAL_REDLINE_PROMPT,
                    source="acute_medical_redline",
                )
            )


class TurnBudgetGuardrailHook(BaseTurnHook):
    """确定性步数与 Token 预算防护栏：收尾步禁工具、超预算禁派发新后台任务。"""

    def before_iteration(self, ctx: TurnHookContext) -> None:
        if ctx.is_closing_step:
            ctx.dynamic_sections.append(
                ContextSection(
                    content=_CLOSING_GUARDRAIL_PROMPT,
                    source="react_closing_guardrail",
                )
            )
        elif ctx.over_turn_budget:
            ctx.dynamic_sections.append(
                ContextSection(
                    content=_TOKEN_BUDGET_GUARDRAIL_PROMPT,
                    source="react_token_budget_guardrail",
                )
            )


class PiiInputMaskingHook(BaseTurnHook):
    """轻量级出域 PII 正则脱敏钩子（redact 策略，不阻断正常对话，不修改持久化历史）。

    默认对高风险的 18 位中国居民身份证号与 16-19 位银行卡号在送往外部 LLM 前进行占位符替换；
    手机号与邮箱默认不强制遮蔽（避免误伤需要联系信息或明确输入的业务场景），可按需开启。
    """

    def __init__(
        self,
        *,
        mask_id_card: bool = True,
        mask_bank_card: bool = True,
        mask_phone: bool = False,
        mask_email: bool = False,
    ) -> None:
        self.mask_id_card = mask_id_card
        self.mask_bank_card = mask_bank_card
        self.mask_phone = mask_phone
        self.mask_email = mask_email

    def redact_text(self, text: str) -> str:
        if not text:
            return text
        masked = text
        if self.mask_id_card:
            masked = _CN_ID_CARD_PAT.sub("[REDACTED_ID_CARD]", masked)
        if self.mask_bank_card:
            masked = _BANK_CARD_PAT.sub("[REDACTED_BANK_CARD]", masked)
        if self.mask_phone:
            masked = _CN_PHONE_PAT.sub("[REDACTED_PHONE]", masked)
        if self.mask_email:
            masked = _EMAIL_PAT.sub("[REDACTED_EMAIL]", masked)
        return masked

    def _mask_content(self, content: Any) -> tuple[Any, bool]:
        if isinstance(content, str):
            masked = self.redact_text(content)
            return masked, masked != content
        if isinstance(content, list):
            changed = False
            new_parts: list[Any] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                    masked_text = self.redact_text(part["text"])
                    if masked_text != part["text"]:
                        changed = True
                        new_part = dict(part)
                        new_part["text"] = masked_text
                        new_parts.append(new_part)
                        continue
                new_parts.append(part)
            return (new_parts if changed else content), changed
        return content, False

    def before_model(self, ctx: TurnHookContext, messages: list[Any]) -> list[Any]:
        del ctx
        if not (self.mask_id_card or self.mask_bank_card or self.mask_phone or self.mask_email):
            return messages
        out: list[Any] = []
        for msg in messages:
            role = getattr(msg, "role", None) or getattr(msg, "type", None)
            if role not in ("user", "human"):
                out.append(msg)
                continue
            content = getattr(msg, "content", None)
            masked_content, changed = self._mask_content(content)
            if not changed:
                out.append(msg)
                continue
            if hasattr(msg, "model_copy"):
                out.append(msg.model_copy(update={"content": masked_content}))
            else:
                cloned = copy.copy(msg)
                cloned.content = masked_content
                out.append(cloned)
        return out


def default_turn_hooks() -> list[TurnHook]:
    """返回 MojingSessionLoop 默认启用的统一回合防护钩子列表。"""
    return [
        AcuteMedicalRedlineHook(),
        TurnBudgetGuardrailHook(),
        PiiInputMaskingHook(),
    ]
