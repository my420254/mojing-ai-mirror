from __future__ import annotations

from Mojing.context.assembler import ContextBuilder
from Mojing.tools.base import Tool, ToolResult

SKILL_UNLOCK_TOOLS: dict[str, tuple[str, ...]] = {
    "skincare_cabinet": ("mutate_skincare_cabinet", "analyze_image", "unload_skill"),
    "deep_report.offer": ("deep_research", "analyze_image", "unload_skill"),
    "skin_diary.offer_refresh": ("generate_skin_diary", "analyze_image", "unload_skill"),
    "device_connection_help": ("device_command", "device_status", "unload_skill"),
}


class LoadSkillTool(Tool):

    name = "load_skill"

    description = (
        "按需加载本地 SKILL.md 场景规则并解锁对应专属工具。"
        "进入护肤柜变更、深度报告、肌肤日记、提醒或硬件控制场景前先调用本工具；"
        "调用当轮仅输出极短过渡句，正式回复等加载完成后再输出。"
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

    tool_category = "runtime_governance"
    read_only = False
    cacheable = False
    dedupe_writes = False

    def __init__(self) -> None:
        self._context_builder: ContextBuilder | None = None
        self._exposure_state: object | None = None

    def set_context(
        self,
        *,
        context_builder: ContextBuilder | None = None,
        exposure_state: object | None = None,
        **_: object,
    ) -> None:
        self._context_builder = context_builder
        if exposure_state is not None:
            self._exposure_state = exposure_state

    async def execute(self, *, name: str) -> ToolResult:
        if self._context_builder is None:
            return ToolResult(
                content="Error: context_builder is not available for load_skill",
                ok=False,
            )
        if self._context_builder.skill_registry is None:
            return ToolResult(
                content="Error: no skill registry is configured on this agent", ok=False
            )

        skill_name = str(name or "").strip()
        if not skill_name:
            return ToolResult(content="Error: skill name is required", ok=False)

        try:
            materialization = self._context_builder.activate_skill(skill_name)
        except KeyError as exc:
            return ToolResult(content=f"Error: {exc}", ok=False)
        except Exception as exc:
            return ToolResult(
                content=f"Error loading skill '{skill_name}': {exc}", ok=False
            )

        unlock_names = SKILL_UNLOCK_TOOLS.get(skill_name, ())
        if unlock_names and self._exposure_state is not None and hasattr(self._exposure_state, "expose"):
            self._exposure_state.expose(*unlock_names)

        if materialization == "scene":
            return ToolResult(
                content=(
                    f"场景 skill「{skill_name}」已激活，详细规则已载入当前动态上下文。"
                    "请立即依据该规则处理本轮用户输入（若本轮含产品图，直接识别图中品牌与产品名并回复用户），"
                    "不要只回复“我已准备好”。"
                ),
                ok=True,
                persist_to_history=True,
                metadata={"skill_name": skill_name, "materialization": materialization},
            )

        try:
            body = self._context_builder.render_skill_body(skill_name)
        except Exception as exc:
            return ToolResult(
                content=f"Error reading skill '{skill_name}': {exc}", ok=False
            )
        return ToolResult(
            content=body,
            ok=True,
            persist_to_history=True,
            metadata={"skill_name": skill_name, "materialization": materialization},
        )


class UnloadSkillTool(Tool):

    name = "unload_skill"

    description = (
        "当当前 scene 已完成、已不相关，或用户明显切到别的话题时，调用本工具退出已激活的 scene skill。"
        "退出后，不要继续按该 skill 的流程推进。"
    )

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
    tool_category = "runtime_governance"
    read_only = False
    should_defer = True
    cacheable = False
    dedupe_writes = False

    def __init__(self) -> None:
        self._context_builder: ContextBuilder | None = None

    def set_context(
        self, *, context_builder: ContextBuilder | None = None, **_: object
    ) -> None:
        self._context_builder = context_builder

    async def execute(self, *, name: str) -> ToolResult:
        if self._context_builder is None:
            return ToolResult(
                content="Error: context_builder is not available for unload_skill",
                ok=False,
            )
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
