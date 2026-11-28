from __future__ import annotations

from dataclasses import dataclass, field

from Mojing.agent.skin.skin_trend import (
    ConcernTrend,
    render_timeline,
    render_trend_facts,
)

_CLAIM_TOKENS: dict[str, list[str]] = {
    "加重": ["越来越严重", "持续加重", "一直加重", "加重", "恶化", "加剧"],
    "改善": ["好转", "改善", "减轻", "缓解", "变好"],
    "无变化": ["无变化", "没变化", "保持稳定", "一直没变", "始终如一"],
}

_CLAIM_CONTRADICTED_BY: dict[str, set[str]] = {
    "加重": {"持续轻度", "改善"},
    "改善": {"持续重度", "加重"},
    "无变化": {"加重", "改善", "先加重后改善", "先改善后反复"},
}


@dataclass(frozen=True)
class GuardrailResult:
    ok: bool
    violations: list[str] = field(default_factory=list)
    skeleton_description: str = ""
    skeleton_timeline: str = ""


def verify_skin_memory(
    *,
    description: str,
    content: str,
    trends: list[ConcernTrend],
) -> GuardrailResult:
    if not trends:
        return GuardrailResult(ok=True)

    text = f"{description}\n{content}"
    actual_directions = {t.direction for t in trends}
    violations: list[str] = []

    for family, tokens in _CLAIM_TOKENS.items():
        if not any(tok in text for tok in tokens):
            continue
        contradicted_by = _CLAIM_CONTRADICTED_BY.get(family, set())
        if actual_directions and actual_directions <= contradicted_by:
            violations.append(
                f"叙述方向「{family}」与实际趋势 {sorted(actual_directions)} 矛盾"
            )

    if violations:
        return GuardrailResult(
            ok=False,
            violations=violations,
            skeleton_description=render_trend_facts(trends),
            skeleton_timeline=render_timeline(trends),
        )
    return GuardrailResult(ok=True)
