"""
内置工具模块 (Builtin Tools Module)

【设计哲学与定位】
为智能体 (Agent) 提供开箱即用的基石级能力套件。按照业界标准化智能体架构，工具被划分为四大核心支柱：
1. 本地执行与文件系统工具 (FS & Shell)：ReadTool, WriteTool, EditTool, ExecTool
   - 赋予智能体读写工作空间代码、配置文件以及执行受限命令行的基础工程能力。
2. 动态技能扩展工具 (Skills Management)：LoadSkillTool, UnloadSkillTool
   - 实现按需挂载和卸载领域能力（Prompt / SOP / Rules），防止上下文窗口被超长指令撑爆。
3. 动态工具检索与暴露工具 (Tool Search & Progressive Exposure)：ToolSearchTool
   - 解决“海量工具 (100+ 工具) 塞满上下文导致模型选择困难与 Token 浪费”的业界通病，支持工具的渐进式发现。
4. 任务治理与人机对齐工具 (WorkItem Governance)：CreateWorkItemTool, UpdateChecklistTool, AttachEvidenceTool, CompleteWorkItemTool
   - 实现长任务拆解、清单推进状态追踪、结果物证据沉淀与闭环归档。

【行业常见使用范式】
```python
from simpleclaw.tools.registry import ToolRegistry
from simpleclaw.tools.builtin import (
    register_builtin_tools,
    register_tool_search,
    register_work_item_tools,
)

registry = ToolRegistry()
# 1. 注册基础文件与技能工具
register_builtin_tools(registry, workspace="/path/to/project", context_builder=builder)
# 2. 启用工具动态发现
register_tool_search(registry)
# 3. 启用工作项治理工具
register_work_item_tools(registry, store=work_item_store)
```
"""

from simpleclaw.tools.builtin.skill import LoadSkillTool, UnloadSkillTool
from simpleclaw.tools.builtin.tool_search import ToolSearchTool
from simpleclaw.tools.builtin.work_item import (
    AttachEvidenceTool,
    CompleteWorkItemTool,
    CreateWorkItemTool,
    UpdateChecklistTool,
)
from simpleclaw.tools.catalog import ToolExposureState
from simpleclaw.tools.registry import ToolRegistry
from simpleclaw.workitem.store import WorkItemStore

__all__ = [
    # 动态技能编排
    "LoadSkillTool",
    "UnloadSkillTool",
    # 动态工具发现
    "ToolSearchTool",
    # 工作项治理套件
    "CreateWorkItemTool",
    "UpdateChecklistTool",
    "AttachEvidenceTool",
    "CompleteWorkItemTool",
    # 快捷注册工厂函数
    "register_builtin_tools",
    "register_tool_search",
    "register_work_item_tools",
]


def register_builtin_tools(
    registry: ToolRegistry,
    workspace: str | None = None,
    *,
    context_builder: object | None = None,
) -> None:
    """将内置动态技能挂载工具统一注册到给定的 ToolRegistry 中。"""
    del workspace
    for tool_cls in (LoadSkillTool, UnloadSkillTool):
        tool = tool_cls()
        if context_builder is not None:
            tool.set_context(context_builder=context_builder)
        registry.register(tool)


def register_tool_search(
    registry: ToolRegistry,
    exposure_state: ToolExposureState | None = None,
) -> ToolExposureState:
    """注册工具动态检索工具 (ToolSearchTool)，并返回其维护的工具暴露状态

    【大厂标准做法与渐进式发现机制】
    当系统接入大量 (50~500+) 复杂工具时，全量写入 LLM Tools Schema 会带来灾难性的 Token 消耗和模型幻觉。
    通过启用 `tool_search`：
    - LLM 初始仅能感知少量核心工具与 `tool_search`；
    - 当 LLM 需要特定业务能力时，先调用 `tool_search(query="xxx")` 进行语义/关键词搜索；
    - 搜索命中后，`ToolExposureState` 动态标记相关工具为已暴露，下一轮循环 LLM 即可调用具体工具；
    - 极大地降低了 Prompt 成本，同时提升了大模型选用工具的准确率。

    Args:
        registry: 目标工具注册表
        exposure_state: 可选的现有暴露状态实例（若不传则复用注册表当前状态或新建）

    Returns:
        绑定的 ToolExposureState 实例
    """
    state = exposure_state or registry.exposure_state or ToolExposureState()
    registry.set_exposure_state(state)
    registry.register(ToolSearchTool(
        registry.catalog,
        state,
        registry.availability_state,
    ))
    return state


def register_work_item_tools(
    registry: ToolRegistry,
    store: WorkItemStore,
) -> None:
    """注册最小化工作项治理套件 (WorkItem Governance Suite)

    【大厂标准与意义】
    面向复杂、跨多步长耗时的严肃工程任务（如代码重构、全套流程体检等），通过结构化 WorkItem 推进：
    - `create_work_item`: 拆解任务目标并制定清单 (Checklist)
    - `update_checklist`: 实时标记每一步的进展 (pending -> in_progress -> completed)
    - `attach_evidence`: 附着中间产物（文件、图片、日志数据）作为交付凭据
    - `complete_work_item`: 严格复核所有清单项闭环后归档

    Args:
        registry: 目标工具注册表
        store: 工作项持久化底层存储库
    """
    for tool_cls in (
        CreateWorkItemTool,
        UpdateChecklistTool,
        AttachEvidenceTool,
        CompleteWorkItemTool,
    ):
        tool = tool_cls(store)
        # 幂等注册检查，避免因重复调用注册导致冲突或告警
        if tool.name not in registry.tool_names:
            registry.register(tool)
