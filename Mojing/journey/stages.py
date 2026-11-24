"""用户护肤旅程阶段定义与合法性校验工具模块。

在魔镜 AI 护肤系统中，用户在使用过程中会经历不同的成长阶段:
从最初的新手阶段(novice)，到探索阶段(explore)，再到深度成熟阶段(mature)。
本模块定义了所有受支持的阶段常量与集合，确保整个系统的阶段流转受控，
防止非法阶段字符串注入导致下游路由、提示词加载或业务决策异常。
"""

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
    """校验给定的输入对象是否为当前系统支持的合法用户旅程阶段。

    入参说明:
        value: 待检查的阶段标识，可以是字符串、None 或其他任意对象。

    返回值:
        如果去掉两端空格并转小写后的字符串存在于合法阶段集合中，返回 True；否则返回 False。

    设计考虑:
        这里采用 frozenset 结合规范化清洗进行 O(1) 匹配，能够稳健抵御脏数据或 None 输入，
        避免在会话初始化或数据库反序列化时抛出 AttributeError 异常。
    """
    return str(value or "").strip().lower() in VALID_JOURNEY_STAGE_SET
