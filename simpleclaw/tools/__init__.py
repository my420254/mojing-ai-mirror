"""
【SimpleClaw 工具治理与执行核心模块 (Tool Governance & Execution Layer)】

================================================================================
【设计背景与工业级演进】
在简单的 Agent 实现中,工具通常直接塞给大模型,一旦系统工具达到数十个,会导致:
1. 「Schema 爆炸与上下文污染」: 仅仅工具描述就消耗数千 Token,模型理解变钝且成本陡增;
2. 「并发竞态与状态穿透」: 多租户共享工具对象造成串门;
3. 「高危副作用缺乏管控」: 删库、转账等破坏性工具缺乏审批流(Human-in-the-Loop)与中途打断保护。

SimpleClaw 工具体系构建了世界级的「工具全生命周期治理框架」:
- 抽象基类 (`Tool` & `ToolResult`): 划分 inline 与 durable,解耦 needs_followup;
- 延迟暴露与搜索 (`ToolCatalog`, `ToolExposureState`, `ToolSearchTool`):
  按需暴露核心工具,不常用工具放入目录,模型通过自然语言搜索动态激活;
- 动态可用性策略 (`ToolAvailabilityPolicy`): 基于用户角色与场景动态开关工具;
- 中途打断与脱钩 (`InterruptPolicy`): 用户插话时,只读查询立即 cancel,持久化写操作平滑 detach;
- 全链路调用追踪与审批 (`ToolInvocationStore` & `ToolApprovalStore`): 审计可落盘,高危动作可拦截。
"""

from simpleclaw.tools.attention import DeferredToolsAttentionProvider
from simpleclaw.tools.base import Tool, ToolExposureScope, ToolResult, ToolRiskLevel
from simpleclaw.tools.builtin.tool_search import ToolSearchTool
from simpleclaw.tools.builtin.skill import LoadSkillTool, UnloadSkillTool
from simpleclaw.tools.builtin.work_item import (
    AttachEvidenceTool,
    CompleteWorkItemTool,
    CreateWorkItemTool,
    UpdateChecklistTool,
)
from simpleclaw.tools.catalog import (
    ToolAvailabilityState,
    ToolCatalog,
    ToolDescriptor,
    ToolExposureState,
)
from simpleclaw.tools.registry import ToolRegistry
from simpleclaw.tools.state import (
    DefaultToolAvailabilityPolicy,
    InMemoryToolStateStore,
    ToolAvailabilityPolicy,
    ToolStateStore,
)

__all__ = [
    # 工具基类、结果与风险等级
    "Tool",
    "ToolResult",
    "ToolRiskLevel",
    "ToolExposureScope",
    # 延迟工具注意力提示提供者
    "DeferredToolsAttentionProvider",
    # WorkItem 任务治理内置工具
    "CreateWorkItemTool",
    "UpdateChecklistTool",
    "AttachEvidenceTool",
    "CompleteWorkItemTool",
    # 目录、描述符与暴露状态
    "ToolCatalog",
    "ToolDescriptor",
    "ToolAvailabilityState",
    "ToolExposureState",
    # 可用性策略与状态存储
    "ToolAvailabilityPolicy",
    "DefaultToolAvailabilityPolicy",
    "ToolStateStore",
    "InMemoryToolStateStore",
    # 工具动态搜索与技能管理内置工具
    "ToolSearchTool",
    "LoadSkillTool",
    "UnloadSkillTool",
    # 工具集中注册表
    "ToolRegistry",
]
