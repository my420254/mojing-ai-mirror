"""皮肤趋势计算器（纯函数）。

输入 nb_tenant_skin_profiles 多行，输出每 (concern, region) 的严格三档 severity
序列、方向、窗口、coverage，并渲染"趋势事实块"（喂 memory_extract prompt）与
"逐日时间线"（写入 memory content）。

设计约束（来自 spec D6）：
- 趋势数字（严重度/日期/方向）一律由代码算，LLM 不许直接出数。
- 严格保留三档严重度（轻/中/重 = 1/2/3），不沿用展示层的中度→重度折叠。
- business_date 按 04:00 边界（复用 skin_diary_time 的北京时区语义）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from Mojing.utils.skin_diary_time import to_beijing_time

# concern → 固定主题组。LLM 不许新造 topic；本表用于趋势事实块的分组标签。
_CONCERN_THEME: dict[str, str] = {
    "黑头": "毛孔与黑头", "粉刺": "毛孔与黑头", "毛孔": "毛孔与黑头", "闭口": "毛孔与黑头",
    "丘疹": "痘痘炎症", "脓疱": "痘痘炎症", "痘印": "痘痘炎症", "痤疮": "痘痘炎症",
    "泛红": "泛红敏感", "红血丝": "泛红敏感", "敏感": "泛红敏感",
    "色斑": "色斑暗沉", "暗沉": "色斑暗沉", "色沉": "色斑暗沉",
}

_SEVERITY_TEXT_TO_LEVEL: dict[str, int] = {"轻度": 1, "中度": 2, "重度": 3}


def severity_to_level(signal: dict[str, Any]) -> int:
    """三档严格映射（不折叠中度）。severity 文本优先，回退 severityLevel。"""
    raw = str(signal.get("severity") or "").strip()
    if raw in _SEVERITY_TEXT_TO_LEVEL:
        return _SEVERITY_TEXT_TO_LEVEL[raw]
    try:
        lvl = int(signal.get("severityLevel") or signal.get("severity_level") or 0)
    except (TypeError, ValueError):
        lvl = 0
    if lvl >= 2:
        return 3
    if lvl == 1:
        return 1
    return 0


def concern_theme(concern: str) -> str:
    """concern → 固定主题组；未知 concern 兜底为"其他皮肤问题"。"""
    for key, theme in _CONCERN_THEME.items():
        if key in concern:
            return theme
    return "其他皮肤问题"


def business_date_of(moment: datetime) -> date:
    """按 04:00 边界取业务日：北京时间减 4 小时后取日期。"""
    beijing = to_beijing_time(moment)
    return (beijing - timedelta(hours=4)).date()


@dataclass(frozen=True)
class SeverityPoint:
    business_date: date
    level: int  # 0–3，严格三档


@dataclass(frozen=True)
class ConcernTrend:
    concern: str
    region: str
    theme: str
    points: tuple[SeverityPoint, ...]
    direction: str
    window_start: date
    window_end: date
    coverage: float


def _split_regions(location_text: str) -> list[str]:
    parts = [p.strip() for p in str(location_text or "").split("·")]
    return [p for p in parts if p] or ["全脸"]


def _classify_direction(levels: list[int]) -> str:
    """基于严重度序列判方向。"""
    nonzero = [lv for lv in levels if lv > 0]
    if not nonzero:
        return "无有效记录"
    if len(levels) == 1:
        return "仅一次记录"
    if len(set(levels)) == 1:
        return "持续无变化"
    first, last = levels[0], levels[-1]
    peak = max(levels)
    trough = min(levels)
    # 先加重后改善：中段出现高于首尾的峰
    if peak > first and peak > last and last <= first:
        return "先加重后改善"
    if all(levels[i] <= levels[i + 1] for i in range(len(levels) - 1)):
        return "持续加重"
    if all(levels[i] >= levels[i + 1] for i in range(len(levels) - 1)):
        return "缓降改善"
    if trough < first and trough < last and last >= first:
        return "先改善后反复"
    return "波动"


def compute_trends(profiles: list[dict[str, Any]]) -> list[ConcernTrend]:
    """聚合多行 profiles → 每 (concern, region) 一条趋势。

    profiles 顺序不限（内部按 business_date 排序）。同一业务日多行取该日最高严重度。
    """
    # (concern, region) -> {business_date: level}
    buckets: dict[tuple[str, str], dict[date, int]] = {}
    for profile in profiles:
        created = profile.get("created_at")
        if not isinstance(created, datetime):
            continue
        bdate = business_date_of(created)
        signals = profile.get("signals_json") or []
        if not isinstance(signals, list):
            continue
        for signal in signals:
            if not isinstance(signal, dict):
                continue
            concern = str(signal.get("signalCode") or signal.get("signal_code") or "").strip()
            if not concern:
                continue
            level = severity_to_level(signal)
            if level == 0:
                continue
            for region in _split_regions(signal.get("locationText") or signal.get("location_text") or ""):
                key = (concern, region)
                day_map = buckets.setdefault(key, {})
                day_map[bdate] = max(day_map.get(bdate, 0), level)

    if not buckets:
        return []

    trends: list[ConcernTrend] = []
    for (concern, region), day_map in buckets.items():
        ordered_dates = sorted(day_map.keys())
        points = tuple(SeverityPoint(d, day_map[d]) for d in ordered_dates)
        levels = [p.level for p in points]
        cwindow_days = (ordered_dates[-1] - ordered_dates[0]).days + 1
        coverage = len(ordered_dates) / cwindow_days if cwindow_days > 0 else 0.0
        window_start = ordered_dates[0]
        window_end = ordered_dates[-1]
        trends.append(ConcernTrend(
            concern=concern,
            region=region,
            theme=concern_theme(concern),
            points=points,
            direction=_classify_direction(levels),
            window_start=window_start,
            window_end=window_end,
            coverage=coverage,
        ))
    # 稳定排序：主题 → concern → region
    trends.sort(key=lambda t: (t.theme, t.concern, t.region))
    return trends


_LEVEL_TEXT = {0: "无", 1: "轻度", 2: "中度", 3: "重度"}


def _fmt_date(d: date) -> str:
    return f"{d.month}.{d.day}"


def render_trend_facts(trends: list[ConcernTrend]) -> str:
    """渲染喂给 memory_extract prompt 的"趋势事实块"（代码供数，权威）。"""
    if not trends:
        return "（暂无可用皮肤画像，跳过皮肤趋势刷新）"
    lines = ["以下皮肤趋势事实由系统从历史画像精确算出，severity_timeline 的数字必须照抄，不得改动："]
    for t in trends:
        span = f"{_fmt_date(t.window_start)}-{_fmt_date(t.window_end)}"
        cov = f"{int(round(t.coverage * 100))}%"
        lines.append(
            f"- {t.concern}（{t.region}）{span} {t.direction}"
            f"（首{_LEVEL_TEXT[t.points[0].level]}/末{_LEVEL_TEXT[t.points[-1].level]}，覆盖{cov}）"
        )
    return "\n".join(lines)


def render_timeline(trends: list[ConcernTrend]) -> str:
    """渲染写入 memory content 的逐日时间线（代码维护，可整体重算）。"""
    if not trends:
        return ""
    blocks: list[str] = []
    for t in trends:
        head = f"{t.concern}（{t.region}）："
        rows = [f"  {_fmt_date(p.business_date)} {_LEVEL_TEXT[p.level]}" for p in t.points]
        blocks.append(head + "\n" + "\n".join(rows))
    return "\n\n".join(blocks)
