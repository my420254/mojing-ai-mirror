"""SkillTool —— 按需读取或激活本地 SKILL.md。"""

from __future__ import annotations

from simpleclaw.context.builder import ContextBuilder
from simpleclaw.tools.base import Tool, ToolResult


class LoadSkillTool(Tool):
    """Load one registered skill by name.

    observation skill:
      - returns the skill body as a normal tool observation

    scene skill:
      - activates the skill on the current ContextBuilder
      - does not persist the activation ack into message history
    """

    name = "load_skill"
    description = (
        "Load a registered local skill by name. "
        "Use when the current scene clearly needs the detailed guidance from a SKILL.md."
    )
    parameters = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "The registered skill name to load.",
            },
        },
        "required": ["name"],
    }
    needs_followup = True
    tool_category = "sync_read"
    read_only = True

    def __init__(self) -> None:
        self._context_builder: ContextBuilder | None = None

    def set_context(self, *, context_builder: ContextBuilder | None = None, **_: object) -> None:
        self._context_builder = context_builder

    async def execute(self, *, name: str) -> ToolResult:
        if self._context_builder is None:
            return ToolResult(content="Error: context_builder is not available for load_skill", ok=False)
        if self._context_builder.skill_registry is None:
            return ToolResult(content="Error: no skill registry is configured on this agent", ok=False)

        skill_name = str(name or "").strip()
        if not skill_name:
            return ToolResult(content="Error: skill name is required", ok=False)

        try:
            materialization = self._context_builder.activate_skill(skill_name)
        except KeyError as exc:
            return ToolResult(content=f"Error: {exc}", ok=False)
        except Exception as exc:
            return ToolResult(content=f"Error loading skill '{skill_name}': {exc}", ok=False)

        if materialization == "scene":
            return ToolResult(
                content=f"Activated scene skill '{skill_name}'.",
                ok=True,
                persist_to_history=False,
                metadata={"skill_name": skill_name, "materialization": materialization},
            )

        try:
            body = self._context_builder.render_skill_body(skill_name)
        except Exception as exc:
            return ToolResult(content=f"Error reading skill '{skill_name}': {exc}", ok=False)
        return ToolResult(
            content=body,
            ok=True,
            persist_to_history=True,
            metadata={"skill_name": skill_name, "materialization": materialization},
        )


class UnloadSkillTool(Tool):
    """Deactivate one previously activated scene skill."""

    name = "unload_skill"
    description = "Deactivate a previously activated scene skill by name."
    parameters = {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "The active scene skill name to unload.",
            },
        },
        "required": ["name"],
    }
    needs_followup = False
    tool_category = "sync_read"
    read_only = True

    def __init__(self) -> None:
        self._context_builder: ContextBuilder | None = None

    def set_context(self, *, context_builder: ContextBuilder | None = None, **_: object) -> None:
        self._context_builder = context_builder

    async def execute(self, *, name: str) -> ToolResult:
        if self._context_builder is None:
            return ToolResult(content="Error: context_builder is not available for unload_skill", ok=False)
        skill_name = str(name or "").strip()
        if not skill_name:
            return ToolResult(content="Error: skill name is required", ok=False)
        self._context_builder.deactivate_skill(skill_name)
        return ToolResult(
            content=f"Deactivated scene skill '{skill_name}'.",
            ok=True,
            persist_to_history=False,
            metadata={"skill_name": skill_name},
        )
