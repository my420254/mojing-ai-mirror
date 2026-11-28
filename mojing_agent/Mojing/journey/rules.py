from __future__ import annotations

from Mojing.storage.tenant_state_repo import TenantStateRepository

_EVENT_MILESTONE_MAP: dict[str, str] = {
    "skin_diary_generated": "skin_diary_generated",
}


def _maybe_promote(stage: str, milestones: dict) -> str:
    if stage == "novice" and milestones.get("skin_diary_generated"):
        return "explore"
    return stage


async def record_journey_event(
    repo: TenantStateRepository,
    tenant_key: str,
    event: str,
) -> tuple[str, str]:
    journey = await repo.get_journey(tenant_key)
    stage_before = journey["stage"]
    milestones = dict(journey["milestones"])

    milestone = _EVENT_MILESTONE_MAP.get(event)
    if milestone and not milestones.get(milestone):
        milestones[milestone] = True

    stage_after = _maybe_promote(stage_before, milestones)

    if stage_after != stage_before or milestones != journey["milestones"]:
        await repo.save_journey(
            tenant_key,
            {
                "stage": stage_after,
                "milestones": milestones,
            },
        )

    return stage_before, stage_after
