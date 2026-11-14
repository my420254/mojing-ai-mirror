"""
【DeferredToolsAttentionProvider 隐藏工具注意力提醒提供者】

================================================================================
【设计背景: 动态工具发现 (Progressive Tool Disclosure)】
当 Agent 接入的工具数量超过 15~30 个时,如果把所有工具的详细 JSON Schema 全部暴露在请求中:
1. 占用几千 Token,推高成本;
2. 模型面临过多选项产生幻觉或决策混乱(Choice Overload)。

SimpleClaw 采用「延迟暴露策略」:
- 默认只对大模型暴露最核心的 3~5 个常用工具(如 `tool_search`, `read`, `write`);
- 剩下的专业工具(如复杂的数据同步、特定报表生成)标记为 `should_defer=True`,暂时对模型隐藏。
- 但如何让大模型知道这些隐藏工具的存在?
  `DeferredToolsAttentionProvider` 充当了"能力告示牌":
  通过单轮/条件注意包 (`AttentionPacket`),在最新用户提问上方浮动提醒一句:
  *"部分工具未直接暴露给模型。如当前可见工具不足以完成任务，请先调用 tool_search 搜索隐藏能力。"*
  并列出若干可搜索能力示例,模型在需要时主动调用 `tool_search` 唤醒该工具!
"""

from __future__ import annotations

from dataclasses import dataclass, field

from simpleclaw.context.providers import AttentionPacket, ContextBuildContext
from simpleclaw.tools.catalog import (
    ToolAvailabilityState,
    ToolCatalog,
    ToolDescriptor,
    ToolExposureState,
)


@dataclass(slots=True)
class DeferredToolsAttentionProvider:
    """向大模型暴露隐藏工具存在事实的注意力提供者。

    【核心特性 (State-Driven, Not Intent-Driven)】:
    本提供者是纯「状态驱动」而非「意图猜测驱动」:
    - 它绝不使用花哨的关键词匹配去猜测用户的提问意图;
    - 它只客观对比 `ToolCatalog`(总能力目录) 与 `ToolExposureState`(当前已暴露工具清单);
    - 一旦检测到存在有资格使用但尚未暴露的隐藏工具,才精准输出告示通知。
    """

    catalog: ToolCatalog
    exposure_state: ToolExposureState
    availability_state: ToolAvailabilityState = field(default_factory=ToolAvailabilityState)
    max_items: int = 5
    source: str = "deferred_tools_delta"
    priority: int = 90

    async def collect_attention(self, ctx: ContextBuildContext) -> list[AttentionPacket]:
        """按状态收集隐藏工具提醒数据包。"""
        del ctx

        # 1. 过滤出当前允许被大模型使用的全部延迟工具
        searchable = self._searchable_deferred_tools()
        if not searchable:
            return []

        # 2. 进一步排除当前轮次已经在上下文中对大模型可见的工具
        hidden = self._hidden_deferred_tools(searchable)
        if not hidden:
            return []

        # 3. 截取前 max_items 个作为示例呈现
        examples = searchable[: max(1, self.max_items)]
        content = _render_deferred_tools_notice(examples)
        return [
            AttentionPacket(
                content=content,
                source=self.source,
                priority=self.priority,
                lifetime="until_changed",
                placement="before_last_user",  # 浮动插在最新用户提问前
                metadata={
                    "searchable_deferred_tools": [tool.name for tool in searchable],
                    "max_items": self.max_items,
                },
            )
        ]

    def _searchable_deferred_tools(self) -> list[ToolDescriptor]:
        """从目录中找出所有符合延迟搜索资格的工具描述符。"""
        descriptors: list[ToolDescriptor] = []
        for descriptor in self.catalog.descriptors():
            if not self.availability_state.is_eligible(descriptor.name):
                continue
            if descriptor.should_defer and not descriptor.always_load:
                descriptors.append(descriptor)
        return descriptors

    def _hidden_deferred_tools(
        self,
        searchable: list[ToolDescriptor],
    ) -> list[ToolDescriptor]:
        """过滤出尚未在当前上下文中激活暴露的隐藏工具列表。"""
        visible_names = set(self.exposure_state.visible_tool_names(self.catalog))
        return [
            descriptor
            for descriptor in searchable
            if descriptor.name not in visible_names
        ]


def _render_deferred_tools_notice(examples: list[ToolDescriptor]) -> str:
    """渲染轻量告示文本,指引大模型按需搜索。"""
    lines = [
        "部分工具未直接暴露给模型。如当前可见工具不足以完成任务，请先调用 `tool_search` 搜索隐藏能力。",
        "",
        "可搜索能力示例：",
    ]
    lines.extend(_tool_line(descriptor) for descriptor in examples)
    return "\n".join(lines)


def _tool_line(descriptor: ToolDescriptor) -> str:
    """单行格式化工具提示,附带风险等级、审批要求与破坏性副作用标记。"""
    summary = _summary_text(descriptor)
    risk = f"risk={descriptor.risk_level}"
    approval = ", requires_approval" if descriptor.requires_approval else ""
    destructive = ", destructive" if descriptor.destructive else ""
    return f"- {descriptor.name}: {summary} ({risk}{approval}{destructive})"


def _summary_text(descriptor: ToolDescriptor) -> str:
    """提取简短描述,优先使用 description 或 search_hint。"""
    text = descriptor.description or descriptor.search_hint or descriptor.tool_category
    return _truncate(str(text).strip(), 80) or "hidden tool"


def _truncate(text: str, limit: int) -> str:
    """超长文本安全截断。"""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."
