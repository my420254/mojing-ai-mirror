"""用户护肤旅程阶段跃迁规则与事件持久化逻辑。

在魔镜 Agent 架构中，用户的护肤旅程状态不应当随意在零散的业务代码中硬编码跳转，
而是统一收口在纯声明式的状态机规则中。
本模块集中管理所有里程碑到阶段跃迁的映射，例如当用户首次成功生成肌肤日记时，
系统会自动将其从新手阶段(novice)提升为探索阶段(explore)。
这种集中化收敛保证了业务规则单一真实可信，极大降低了系统维护成本。
"""

from __future__ import annotations

from Mojing.storage.tenant_state_repo import TenantStateRepository

# 事件名到对应里程碑键名的映射字典
_EVENT_MILESTONE_MAP: dict[str, str] = {
    "skin_diary_generated": "skin_diary_generated",
}


def _maybe_promote(stage: str, milestones: dict) -> str:
    """根据当前累计达成的里程碑判断是否满足阶段跃迁条件。

    入参说明:
        stage: 跃迁前的当前旅程阶段名称，例如 "novice"。
        milestones: 租户当前已达成的所有里程碑布尔字典。

    返回值:
        如果达成晋级条件则返回新的阶段名称；若不满足则原样返回当前阶段。

    生产考量:
        当前阶段规则保证单向递增推进，避免用户状态由于单次失败而产生不可逆的回退抖动。
    """
    if stage == "novice" and milestones.get("skin_diary_generated"):
        return "explore"
    return stage


async def record_journey_event(
    repo: TenantStateRepository,
    tenant_key: str,
    event: str,
) -> tuple[str, str]:
    """记录一次用户旅程里程碑事件，并在满足条件时推进阶段并持久化到数据库。

    入参说明:
        repo: 租户状态仓库实例，负责与持久化底层存储交互。
        tenant_key: 租户唯一标识，用于定位具体用户的旅程记录。
        event: 触发的业务事件名称，如 "skin_diary_generated"。

    返回值:
        包含两个元素的元组: (变更前阶段, 变更后阶段)，调用方可通过两者的差异判断是否发生了实质跃迁。

    设计考虑:
        1. 幂等防重: 已经标记过的里程碑不会重复触发状态写入。
        2. 脏写优化: 仅在阶段确实改变或里程碑新增时才执行数据库更新，避免高并发下对数据库产生无谓的写压力。
    """
    journey = await repo.get_journey(tenant_key)
    stage_before = journey["stage"]
    milestones = dict(journey["milestones"])

    # 标记里程碑: 幂等防重，已标记的里程碑不重复写入
    milestone = _EVENT_MILESTONE_MAP.get(event)
    if milestone and not milestones.get(milestone):
        milestones[milestone] = True

    stage_after = _maybe_promote(stage_before, milestones)

    # 仅在旅程阶段或里程碑真正发生改变时才写数据库，避免产生无用 IO
    if stage_after != stage_before or milestones != journey["milestones"]:
        await repo.save_journey(
            tenant_key,
            {
                "stage": stage_after,
                "milestones": milestones,
            },
        )

    return stage_before, stage_after
