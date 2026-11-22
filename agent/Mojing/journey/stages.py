"""用户旅程各阶段常量枚举与阶段名称标准化辅助函数。"""

from __future__ import annotations

DEFAULT_JOURNEY_STAGE = "novice"
JOURNEY_STAGE_NOVICE = "novice"
JOURNEY_STAGE_EXPLORE = "explore"
JOURNEY_STAGE_MATURE = "mature"
VALID_JOURNEY_STAGES: tuple[str, ...] = (
    JOURNEY_STAGE_NOVICE,
    JOURNEY_STAGE_EXPLORE,
    JOURNEY_STAGE_MATURE,
)
VALID_JOURNEY_STAGE_SET = frozenset(VALID_JOURNEY_STAGES)


def is_valid_journey_stage(value: object) -> bool:
    return str(value or "").strip().lower() in VALID_JOURNEY_STAGE_SET
