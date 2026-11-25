"""
技能动态装载与卸载工具 (Skill Management Tools)

【架构设计背景与物化模式 (Materialization)】
在现代高阶智能体架构中，一个 Agent 可能具备几十个针对不同复杂业务场景的专业技能 (Skill，通常为 SKILL.md 定义的 SOP 规则)。
如果将所有技能的完整正文从第一轮开始就塞进 Prompt，不仅消耗高昂 Token，而且各个领域的强规则会互相干扰(例如客服规则与退款审批规则冲突)。
因此，本模块实现了行业领先的“两阶段动态技能物化 (Progressive Skill Materialization)”机制：

1. observation 物化模式(单次查阅型技能)：
   - 特点：技能内容作为常规工具执行结果 (ToolResult / ToolResultMessage) 单次返回给 LLM。
   - 适用场景：查询类、一次性指南、临时代码规范。
   - 优势：随会话历史自然向后滚动并可被会话截断器或记忆压缩器按需折叠。

2. scene 物化模式(持续场景型技能)：
   - 特点：调用 'activate_skill(skill_name)'，将技能正文常驻注入到当前轮及后续轮的上下文构造器 (ContextBuilder) 动态 Prompt 尾部！
   - 历史落盘优化：返回给对话历史的消息仅为一条极短的激活确认语('"场景 skill「xxx」已激活..."')，杜绝全量正文在对话历史中重复冗余落盘。
   - 适用场景：深层多轮业务流(如进入“护肤日志打卡”流、“多步复杂退换货流程”)，要求后续每一轮生成都严格受此场景规范约束。

3. 退出场景技能 ('unload_skill')：
   - 当特定多轮流程执行完毕或用户主动切换话题时，调用 'unload_skill' 将该场景从 ContextBuilder 动态尾部中注销。
"""

from __future__ import annotations

from Mojing.context.assembler import ContextBuilder
from Mojing.tools.base import Tool, ToolResult

SKILL_UNLOCK_TOOLS: dict[str, tuple[str, ...]] = {
    "skincare_cabinet": ("mutate_skincare_cabinet", "analyze_image", "unload_skill"),
    "deep_report.offer": ("deep_research", "analyze_image", "unload_skill"),
    "deep_report": ("deep_research", "analyze_image", "unload_skill"),
    "skin_diary.offer_refresh": ("generate_skin_diary", "analyze_image", "unload_skill"),
    "skin_diary": ("generate_skin_diary", "analyze_image", "unload_skill"),
    "device_connection_help": ("device_command", "device_status", "unload_skill"),
    "reminder": ("manage_reminder", "unload_skill"),
    "memory": ("remember", "unload_skill"),
}


class LoadSkillTool(Tool):
    """动态加载技能工具：按名称加载已注册的 SKILL.md 规范

    两种物化模式行为差异：
    - observation 技能：在 ToolResult.content 中直接返回该技能的完整 markdown 正文。
    - scene 技能：将技能正文激活挂载到 ContextBuilder 的动态系统提示词中，
                 本工具仅向会话历史记录返回极短的确认通知，节省长期记忆 Token。
    """

    # 工具唯一标识
    name = "load_skill"

    # 引导 LLM 在明确进入特定场景时先行加载对应技能，并规范过渡话术行为
    description = (
        "按需加载本地 SKILL.md 场景规则并解锁对应专属工具。"
        "进入护肤柜变更、深度报告、肌肤日记、提醒或硬件控制场景前先调用本工具；"
        "调用当轮仅输出极短过渡句，正式回复等加载完成后再输出。"
    )

    # 参数 Schema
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

    # 加载了新技能指南，模型需要基于最新指导继续输出
    needs_followup = True

    # 运行时状态治理分类(修改 ContextBuilder 激活技能集合，严禁走只读缓存或跳过 execute)
    tool_category = "runtime_governance"
    read_only = False
    cacheable = False
    dedupe_writes = False

    def __init__(self) -> None:
        """初始化加载工具，持有对 ContextBuilder 的弱引用插槽"""
        self._context_builder: ContextBuilder | None = None
        self._exposure_state: object | None = None

    def set_context(
        self,
        *,
        context_builder: ContextBuilder | None = None,
        exposure_state: object | None = None,
        **_: object,
    ) -> None:
        """会话绑定：注入当前轮次的上下文构造器 (ContextBuilder) 与工具暴露状态机。"""
        self._context_builder = context_builder
        if exposure_state is not None:
            self._exposure_state = exposure_state

    async def execute(self, *, name: str) -> ToolResult:
        """执行技能动态挂载

        Args:
            name: 欲加载的已注册技能名称(如 "skin_diary", "code_review")

        Returns:
            ToolResult:
            - scene 模式下返回简短激活确认并注入 Prompt 尾部；
            - observation 模式下返回完整技能 Markdown 文本
        """
        # 1. 基础上下文健全性防御检查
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

        # 2. 触发 ContextBuilder 激活逻辑，获取该技能的物化模式 (materialization: "scene" 或 "observation")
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

        # 3. 分支 A：场景技能 (scene skill)
        # 该模式下，技能全文已通过 activate_skill 挂入 ContextBuilder，在后续 prompt 拼装时常驻 System Prompt 动态尾部。
        # 这里返回给 LLM 的只需是一条极短的确认通知，指导模型不要重复前言，专注进行后续场景问答。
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

        # 4. 分支 B：观察型技能 (observation skill)
        # 该模式下，技能全文直接作为常规工具返回结果嵌入当前轮的消息序列中。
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
    """动态卸载技能工具：退出并停用此前已激活的 scene 场景技能

    【业务价值】
    当用户与智能体完成了特定场景的业务推进(例如退款申请已提交完毕)，或者用户话题发生突变时，
    调用此工具将该技能从 ContextBuilder 动态尾部移除，使智能体恢复默认的中立全局人格与规则，
    彻底避免“上一场景的陈旧规约污染后续无关联对话”。
    """

    # 工具唯一标识
    name = "unload_skill"

    # 供 LLM 理解的退出场景判定指导
    description = (
        "当当前 scene 已完成、已不相关，或用户明显切到别的话题时，调用本工具退出已激活的 scene skill。"
        "退出后，不要继续按该 skill 的流程推进。"
    )

    # 参数 Schema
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

    # 卸载技能通常代表场景收尾，无需强制触发后续轮次
    needs_followup = False
    tool_category = "runtime_governance"
    read_only = False
    should_defer = True
    cacheable = False
    dedupe_writes = False

    def __init__(self) -> None:
        """初始化卸载工具"""
        self._context_builder: ContextBuilder | None = None

    def set_context(
        self, *, context_builder: ContextBuilder | None = None, **_: object
    ) -> None:
        """注入上下文构造器引用"""
        self._context_builder = context_builder

    async def execute(self, *, name: str) -> ToolResult:
        """执行技能动态注销

        Args:
            name: 需要退出的场景技能名称

        Returns:
            ToolResult: 成功退出通知(标记 persist_to_history=False，不污染长期持久化历史)
        """
        if self._context_builder is None:
            return ToolResult(
                content="Error: context_builder is not available for unload_skill",
                ok=False,
            )
        skill_name = str(name or "").strip()
        if not skill_name:
            return ToolResult(content="Error: skill name is required", ok=False)

        # 从 ContextBuilder 的激活技能集合中移除
        self._context_builder.deactivate_skill(skill_name)

        # 结果无需持久化沉淀到长程历史 (persist_to_history=False)，纯粹作为即时调度的内存态切换
        return ToolResult(
            content=f"Deactivated scene skill '{skill_name}'.",
            ok=True,
            persist_to_history=False,
            metadata={"skill_name": skill_name},
        )
