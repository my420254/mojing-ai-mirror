from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from simpleclaw.skills import SkillRegistry

_SKILLS_ROOT = Path(__file__).parent


@lru_cache(maxsize=1)
def get_skill_registry() -> SkillRegistry:
    """Return the shared Mojing skill registry.

    The registry is discovered once at process startup usage time and then
    reused by main agent and subagents so skill metadata/body stay consistent
    across lanes.
    """
    return SkillRegistry([_SKILLS_ROOT])


__all__ = ["get_skill_registry"]
