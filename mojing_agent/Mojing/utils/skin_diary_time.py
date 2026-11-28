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

    should_consider: bool
    business_date: date | None
    diary_slot: str | None
    generation_reason: str | None
    local_time: datetime


@dataclass(frozen=True)
class SkinDiaryTimeRange:

    start: datetime
    end: datetime


def to_beijing_time(moment: datetime | None = None) -> datetime:

    if moment is None:
        return datetime.now(BEIJING_TZ)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=BEIJING_TZ)
    return moment.astimezone(BEIJING_TZ)


def resolve_skin_diary_generation_window(
    moment: datetime | None = None,
) -> SkinDiaryGenerationWindow:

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
