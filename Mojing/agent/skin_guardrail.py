"""皮肤记忆数字护栏（纯函数）。

落库前校验 LLM 写的 skin 条目里的方向/严重度叙述是否与代码算的趋势矛盾。
矛盾则拒该行、回退到代码骨架（描述层），宁可少叙事也不写错数字（spec §4.3）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from Mojing.agent.skin_trend import ConcernTrend, render_trend_facts, render_timeline

# 互斥方向词：若描述含 A 但趋势方向是与之冲突的 B，则判矛盾。
_DIRECTION_TOKENS: dict[str, str] = {
    "持续加重": "持续加重",
    "越来越严重": "持续加重",
    "一直加重": "持续加重",
    "先加重后改善": "先加重后改善",
    "持续无变化": "持续无变化",
    "无变化": "持续无变化",
    "缓降": "缓降改善",
    "持续改善": "缓降改善",
    "好转": "缓降改善",
}

# 方向之间的"冲突表"：key 与 value 集合互斥。
_CONFLICTS: dict[str, set[str]] = {
    "持续加重": {"先加重后改善", "持续无变化", "缓降改善"},
    "先加重后改善": {"持续加重", "持续无变化"},
    "持续无变化": {"持续加重", "先加重后改善", "缓降改善"},
    "缓降改善": {"持续加重", "持续无变化"},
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
    """校验 description/content 的方向叙述与 trends 是否矛盾。"""
    if not trends:
        return GuardrailResult(ok=True)

    text = f"{description}\n{content}"
    actual_directions = {t.direction for t in trends}
    violations: list[str] = []
    flagged: set[str] = set()  # 已记一次的 claimed 方向，避免同义/子串 token 重复报

    for token, claimed in _DIRECTION_TOKENS.items():
        if token not in text or claimed in flagged:
            continue
        conflicts = _CONFLICTS.get(claimed, set())
        # 若 claimed 与所有实际方向都冲突（没有任何一条趋势支持它），判矛盾。
        if claimed not in actual_directions and actual_directions <= conflicts:
            flagged.add(claimed)
            violations.append(
                f"方向叙述「{claimed}」与实际趋势 {sorted(actual_directions)} 矛盾"
            )

    if violations:
        return GuardrailResult(
            ok=False,
            violations=violations,
            skeleton_description=render_trend_facts(trends),
            skeleton_timeline=render_timeline(trends),
        )
    return GuardrailResult(ok=True)
