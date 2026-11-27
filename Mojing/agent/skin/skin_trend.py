from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from Mojing.utils.skin_diary_time import to_beijing_time

_CONCERN_THEME: dict[str, str] = {
    "黑头": "毛孔与黑头",
    "粉刺": "毛孔与黑头",
    "毛孔": "毛孔与黑头",
    "闭口": "毛孔与黑头",
    "丘疹": "痘痘炎症",
    "脓疱": "痘痘炎症",
    "痘印": "痘痘炎症",
    "痤疮": "痘痘炎症",
    "泛红": "泛红敏感",
    "红血丝": "泛红敏感",
    "敏感": "泛红敏感",
    "色斑": "色斑暗沉",
    "暗沉": "色斑暗沉",
    "色沉": "色斑暗沉",
}

_SEVERITY_TEXT_TO_LEVEL: dict[str, int] = {"轻度": 1, "中度": 2, "重度": 2}

_LEVEL_TEXT = {1: "轻度", 2: "重度"}


def severity_to_level(signal: dict[str, Any]) -> int | None:
    raw = str(signal.get("severity") or "").strip()
    if raw in _SEVERITY_TEXT_TO_LEVEL:
        return _SEVERITY_TEXT_TO_LEVEL[raw]
    lvl_raw = signal.get("severityLevel", signal.get("severity_level"))
    if lvl_raw in (None, ""):
        return None
    try:
        lvl = int(lvl_raw)
    except (TypeError, ValueError):
        return None
    if lvl >= 2:
        return 2
    if lvl == 1:
        return 1
    return None


def concern_theme(concern: str) -> str:
    for key, theme in _CONCERN_THEME.items():
        if key in concern:
            return theme
    return "其他皮肤问题"


def business_date_of(moment: datetime) -> date:
    beijing = to_beijing_time(moment)
    return (beijing - timedelta(hours=4)).date()


@dataclass(frozen=True)
class SeverityPoint:
    business_date: date
    level: int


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


def _signal_concern(signal: dict[str, Any]) -> str:
    return str(
        signal.get("signalCode")
        or signal.get("signal_code")
        or signal.get("code")
        or ""
    ).strip()


def _signal_regions(signal: dict[str, Any]) -> list[str]:
    loc = signal.get("locationText") or signal.get("location_text")
    if loc:
        parts = [p.strip() for p in str(loc).split("·") if p.strip()]
        return parts or ["全脸"]
    regions = signal.get("regions")
    if isinstance(regions, list):
        parts = [str(r).strip() for r in regions if str(r).strip()]
        return parts or ["全脸"]
    if regions:
        parts = [p.strip() for p in str(regions).split("·") if p.strip()]
        return parts or ["全脸"]
    return ["全脸"]


def _classify_direction(levels: list[int]) -> str:
    if not levels:
        return "无有效记录"
    if len(levels) == 1:
        return "仅一次记录"
    distinct = set(levels)
    if distinct == {1}:
        return "持续轻度"
    if distinct == {2}:
        return "持续重度"
    first, last = levels[0], levels[-1]
    if first == 1 and last == 1:
        return "先加重后改善"
    if first == 1 and last == 2:
        return "加重"
    if first == 2 and last == 1:
        return "改善"
    return "先改善后反复"


def compute_trends(profiles: list[dict[str, Any]]) -> list[ConcernTrend]:
    buckets: dict[tuple[str, str], dict[date, int]] = {}
    for profile in profiles:
        created = profile.get("created_at")
        if not isinstance(created, datetime):
            continue
        bdate = business_date_of(created)
        raw_signals = profile.get("signals_json") or []
        if isinstance(raw_signals, str):
            try:
                raw_signals = json.loads(raw_signals)
            except (json.JSONDecodeError, TypeError):
                raw_signals = []
        signals = raw_signals if isinstance(raw_signals, list) else []
        if not signals:
            continue
        for signal in signals:
            if not isinstance(signal, dict):
                continue
            concern = _signal_concern(signal)
            if not concern:
                continue
            level = severity_to_level(signal)
            if level is None:
                continue
            for region in _signal_regions(signal):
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
        trends.append(
            ConcernTrend(
                concern=concern,
                region=region,
                theme=concern_theme(concern),
                points=points,
                direction=_classify_direction(levels),
                window_start=ordered_dates[0],
                window_end=ordered_dates[-1],
                coverage=coverage,
            )
        )
    trends.sort(key=lambda t: (t.theme, t.concern, t.region))
    return trends


def _fmt_date(d: date) -> str:
    return f"{d.month}.{d.day}"


def render_trend_facts(trends: list[ConcernTrend]) -> str:
    if not trends:
        return "（暂无可用皮肤画像，跳过皮肤趋势刷新）"
    lines = [
        "以下皮肤趋势事实由系统从历史画像精确算出，severity_timeline 的数字必须照抄，不得改动："
    ]
    for t in trends:
        span = f"{_fmt_date(t.window_start)}-{_fmt_date(t.window_end)}"
        cov = f"{int(round(t.coverage * 100))}%"
        lines.append(
            f"- {t.concern}（{t.region}）{span} {t.direction}"
            f"（首{_LEVEL_TEXT[t.points[0].level]}/末{_LEVEL_TEXT[t.points[-1].level]}，覆盖{cov}）"
        )
    return "\n".join(lines)


def render_timeline(trends: list[ConcernTrend]) -> str:
    if not trends:
        return ""
    blocks: list[str] = []
    for t in trends:
        head = f"{t.concern}（{t.region}）："
        rows = [
            f"  {_fmt_date(p.business_date)} {_LEVEL_TEXT[p.level]}" for p in t.points
        ]
        blocks.append(head + "\n" + "\n".join(rows))
    return "\n\n".join(blocks)
