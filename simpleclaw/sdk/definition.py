"""
【AgentDefinition 智能体声明式定义规范 (Declarative Agent Definition)】

================================================================================
【设计哲学: 纯声明式且脱敏于具体租户 (Tenant-Agnostic Declarative Spec)】
在传统方案中,定义一个 Agent 往往直接创建一个包含 DB 连接与会话状态的大对象,导致:
- 无法在多个租户间安全共享配置;
- 无法作为单例常驻内存;
- 难以进行版本管理与蓝绿发布。

`AgentDefinition` 是纯粹的「静态能力声明蓝图 (Blueprint)」:
1. 「不可执行性 (Not Executable)」:
   它自身不包含任何运行时循环,也不拥有会话状态。它只声明这个角色叫什么、
   用哪个底座模型、拥有哪些静态法则、有哪些工具、支持哪些技能与子智能体。
2. 「工厂模式延迟绑定 (Factory Pattern)」:
   对于长效记忆等必须与具体租户强绑定的资源,采用 `memory_factory` 延迟函数。
   在进入会话的那一刻,SDK 才会调用工厂传入 `tenant_key` 生产出隔离的存储实例!
3. 「前缀缓存泳道规划 (Cache Lane)」:
   声明了 `cache_lane`,确保同类角色的前缀缓存能够在物理集群中聚合命中。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from simpleclaw.context.providers import (
    AttentionProvider,
    DynamicContextProvider,
    StablePromptProvider,
)

if TYPE_CHECKING:
    from simpleclaw.context.compressor import ContextCompressor
    from simpleclaw.context.emission import AttentionEmissionStore
    from simpleclaw.harness.approval import ToolPermissionPolicy
    from simpleclaw.harness.lifecycle import ToolLifecycle
    from simpleclaw.llm.base import LLMProvider
    from simpleclaw.memory.base import Memory
    from simpleclaw.runtime.completion import RuntimeCompletionRenderer
    from simpleclaw.skills import SkillRegistry
    from simpleclaw.subagent.base import SubagentBase
    from simpleclaw.subagent.definition import SubagentDefinition
    from simpleclaw.tools.base import Tool
    from simpleclaw.tools.invocation import ToolInvocationStore
    from simpleclaw.tools.state import ToolAvailabilityPolicy
    from simpleclaw.workitem.store import WorkItemStore


@dataclass(slots=True)
class AgentDefinition:
    """单个智能体角色的完整声明式规格定义 (Agent Blueprint)。

    【核心参数详解】:
        name (str):
            【作用】智能体唯一名称标识(如 `"skin_advisor"`, `"deep_researcher"` 等)。
        llm (LLMProvider):
            【作用】绑定的基础大语言模型驱动实例(如 VolcengineLLM)。
        stable_sections (list[str]):
            【作用】静态写入 System Prompt 的 Markdown 文本段落列表(人设、公司规章等)。

        stable_prompt_providers (list[StablePromptProvider]):
            【作用】动态产出稳定提示词切片的提供者列表(可享受前缀缓存)。
        dynamic_context_providers (list[DynamicContextProvider]):
            【作用】每轮动态注入上下文的提供者列表(如用户画像、护肤柜库存等)。
        attention_providers (list[AttentionProvider]):
            【作用】浮动注入最新消息前的注意力提供者列表(如任务通知、高优预警)。
        attention_emission_store (AttentionEmissionStore | None):
            【作用】注意力包发放历史去重存储器。
        enable_runtime_completions (bool):
            【作用】是否启用异步任务完成事件向大模型主动发包通知。
        runtime_completion_renderer (RuntimeCompletionRenderer | None):
            【作用】完成事件自定义渲染器。

        memory_factory (Callable[..., Memory | None] | None):
            【核心架构点】长效记忆工厂函数。
            签名形式为 `factory(tenant_key=..., session_key=..., agent_name=...) -> Memory`。
            保证定义本身是通用的,而在会话装配时才精确接入租户数据。
        memory_top_k (int):
            【作用】单轮对话从长效记忆库召回的最大条数(默认 20 条)。
        memory_context_source (str):
            【作用】记忆切片在上下文中的来源标识符,默认为 "memory"。

        enable_work_items (bool):
            【作用】是否为该 Agent 激活 WorkItem 任务治理机制。
        work_item_store (WorkItemStore | None):
            【作用】WorkItem 任务存储库。

        tools (list[Tool]):
            【作用】该智能体所拥有的基础工具实例列表。
        tool_lifecycle (ToolLifecycle | None):
            【作用】工具执行生命周期钩子(可用于统计耗时、上报 APM 监控)。
        tool_permission_policy (ToolPermissionPolicy | None):
            【作用】工具权限与安全风控策略。
        tool_availability_policy (ToolAvailabilityPolicy | None):
            【作用】工具动态可见性策略(如根据用户会员等级动态开放高级工具)。
        enable_tool_search (bool):
            【作用】是否启用延迟工具检索能力(当工具超过 15 个时,将不常用工具延迟隐藏,支持大模型按需搜索)。
        initial_exposed_tools (set[str]):
            【作用】首屏直接对大模型暴露的常用工具名称集合。
        disabled_tools (set[str]):
            【作用】硬性封禁禁用的工具名称黑名单集合。
        invocation_store (ToolInvocationStore | None):
            【作用】工具调用流水审计落库存储。

        skill_registry (SkillRegistry | None):
            【作用】绑定的技能注册表实例。
        include_skill_index (bool):
            【作用】是否自动在 System Prompt 尾部追加所有技能的轻量索引目录。

        mcp_hub (MCPHub | None):
            【作用】Model Context Protocol (MCP) 客户端网关集线器。
        mcp_resource_bindings (list[MCPResourceBinding]):
            【作用】需要拉取的 MCP 动态外部资源绑定列表。

        subagents (list[SubagentBase | SubagentDefinition]):
            【作用】允许调遣的子智能体定义或执行体列表。
        compressor (ContextCompressor | None):
            【作用】会话超长时的上下文滑动窗口智能压缩器。

        cache_lane (str | None):
            【作用】显式前缀缓存泳道标识,未指定时自动回退为 agent 名称。
        max_iterations (int):
            【作用】单轮交互内允许大模型反复调用工具的最大迭代步数上限(默认 20 步)。
        metadata (dict):
            【作用】任意扩展元数据。
    """

    name: str
    llm: "LLMProvider"
    stable_sections: list[str] = field(default_factory=list)

    stable_prompt_providers: list[StablePromptProvider] = field(default_factory=list)
    dynamic_context_providers: list[DynamicContextProvider] = field(default_factory=list)
    attention_providers: list[AttentionProvider] = field(default_factory=list)
    attention_emission_store: "AttentionEmissionStore | None" = None
    enable_runtime_completions: bool = False
    runtime_completion_renderer: "RuntimeCompletionRenderer | None" = None

    memory_factory: Callable[..., "Memory | None"] | None = None
    memory_top_k: int = 20
    memory_context_source: str = "memory"

    enable_work_items: bool = False
    work_item_store: "WorkItemStore | None" = None

    tools: list["Tool"] = field(default_factory=list)
    tool_lifecycle: "ToolLifecycle | None" = None
    tool_permission_policy: "ToolPermissionPolicy | None" = None
    tool_availability_policy: "ToolAvailabilityPolicy | None" = None
    enable_tool_search: bool = True
    initial_exposed_tools: set[str] = field(default_factory=set)
    disabled_tools: set[str] = field(default_factory=set)
    invocation_store: "ToolInvocationStore | None" = None

    skill_registry: "SkillRegistry | None" = None
    include_skill_index: bool = False

    mcp_hub: Any | None = None
    mcp_resource_bindings: list[Any] = field(default_factory=list)

    subagents: list["SubagentBase | SubagentDefinition"] = field(default_factory=list)
    compressor: "ContextCompressor | None" = None

    cache_lane: str | None = None
    max_iterations: int = 20
    metadata: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        """属性合法性自检与防呆校验。"""
        name = str(self.name or "").strip()
        if not name:
            raise ValueError("AgentDefinition.name is required")
        self.name = name
        self.stable_sections = [s for s in self.stable_sections if str(s or "").strip()]
        if self.max_iterations <= 0:
            raise ValueError("AgentDefinition.max_iterations must be positive")
        if self.memory_top_k <= 0:
            raise ValueError("AgentDefinition.memory_top_k must be positive")
        self.memory_context_source = str(self.memory_context_source or "memory").strip() or "memory"
        self.initial_exposed_tools = _clean_names(self.initial_exposed_tools)
        self.disabled_tools = _clean_names(self.disabled_tools)

    @property
    def effective_cache_lane(self) -> str:
        """获取实际生效的前缀缓存泳道名称。"""
        return str(self.cache_lane or self.name).strip() or "agent"


def _clean_names(values: set[str]) -> set[str]:
    """清洗集合中的字符串元素,去除首尾空格并剔除空字符串。"""
    return {
        str(value or "").strip()
        for value in values
        if str(value or "").strip()
    }
