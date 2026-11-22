"""自动生成每日肌肤日记所依据的业务时间窗口划分规则。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

BEIJING_TZ = ZoneInfo("Asia/Shanghai")

DIARY_SLOT_MORNING = "morning"
DIARY_SLOT_MIDDAY = "midday"
DIARY_SLOT_EVENING = "evening"

GENERATION_REASON_AUTO_MORNING = "auto_morning"
GENERATION_REASON_AUTO_MIDDAY_FALLBACK = "auto_midday_fallback"
GENERATION_REASON_AUTO_EVENING = "auto_evening"


@dataclass(frozen=True)
class SkinDiaryGenerationWindow:
    """皮肤档案同步成功事件对应的自动日记生成时间窗口解析结果。"""

    should_consider: bool
    business_date: date | None
    diary_slot: str | None
    generation_reason: str | None
    local_time: datetime


@dataclass(frozen=True)
class SkinDiaryTimeRange:
    """用于数据库查询的左闭右开 ``[start, end)`` 北京时间区间。"""

    start: datetime
    end: datetime


def to_beijing_time(moment: datetime | None = None) -> datetime:
    """将 ``moment`` 统一转换至北京时间（Asia/Shanghai）。

    对于无时区信息的 naive datetime，默认视作已经处于北京时间；由此可确保测试与
    数据库触发逻辑高度确定，同时保证所有生产环境业务决策统一基于单一营业时区。
    """

    if moment is None:
        return datetime.now(BEIJING_TZ)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=BEIJING_TZ)
    return moment.astimezone(BEIJING_TZ)


def resolve_skin_diary_generation_window(
    moment: datetime | None = None,
) -> SkinDiaryGenerationWindow:
    """根据皮肤档案同步成功时刻判定应当触发的自动肌肤日记时段窗口。

    按北京时间统一划分：
    - ``04:00-10:59`` -> 今日早安日记（morning）；
    - ``11:00-17:59`` -> 若当天尚无日记，触发今日午间兜底日记；
    - ``18:00-23:59`` -> 今日晚安日记（evening）；
    - ``00:00-02:59`` -> 归属前一个自然日的晚安日记；
    - ``03:00-03:59`` -> 凌晨静默窗口，不自动触发生成。
    """

    local = to_beijing_time(moment)
    hour = local.hour

    if 4 <= hour < 11:
        return SkinDiaryGenerationWindow(
            should_consider=True,
            business_date=local.date(),
            diary_slot=DIARY_SLOT_MORNING,
            generation_reason=GENERATION_REASON_AUTO_MORNING,
            local_time=local,
        )
    if 11 <= hour < 18:
        return SkinDiaryGenerationWindow(
            should_consider=True,
            business_date=local.date(),
            diary_slot=DIARY_SLOT_MIDDAY,
            generation_reason=GENERATION_REASON_AUTO_MIDDAY_FALLBACK,
            local_time=local,
        )
    if 18 <= hour < 24:
        return SkinDiaryGenerationWindow(
            should_consider=True,
            business_date=local.date(),
            diary_slot=DIARY_SLOT_EVENING,
            generation_reason=GENERATION_REASON_AUTO_EVENING,
            local_time=local,
        )
    if 0 <= hour < 3:
        return SkinDiaryGenerationWindow(
            should_consider=True,
            business_date=local.date() - timedelta(days=1),
            diary_slot=DIARY_SLOT_EVENING,
            generation_reason=GENERATION_REASON_AUTO_EVENING,
            local_time=local,
        )

    return SkinDiaryGenerationWindow(
        should_consider=False,
        business_date=None,
        diary_slot=None,
        generation_reason=None,
        local_time=local,
    )
