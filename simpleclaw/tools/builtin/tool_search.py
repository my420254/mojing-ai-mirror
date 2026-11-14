"""
运行时工具动态发现工具 (ToolSearchTool)

【架构背景与设计哲学】
在大规模企业级智能体（Agent）系统中，平台可能集成了数百个专业工具（如各类云资源管理、数据库查询、内网 API 调用等）。
如果将所有工具的 Schema 一次性全量放入 LLM 的 Prompt 中：
1. 上下文成本极高：几百个工具的 JSON Schema 会轻易吃掉数万 Token，大幅推高调用延迟与成本；
2. 检索混淆与幻觉：LLM 在面临过多候选工具时，注意力会被严重稀释，导致“选择困难症”或参数错乱；
3. 动态扩展受限：无法根据业务场景动态增减或隔离工具。

【渐进式暴露机制 (Progressive Tool Exposure)】
为了解决上述痛点，系统将绝大部分冷门或特定场景工具标记为“延后暴露 (deferred)”，初始对 LLM 隐藏。
仅常驻加载本工具 `tool_search`：
- 当 LLM 发现当前可见工具无法满足需求时，主动调用 `tool_search(query="查询用户画像")`；
- 本工具在底层 `ToolCatalog` 中进行语义/关键词匹配检索；
- 命中的工具被动态注册进 `ToolExposureState`（标记为已发现）；
- 在下一轮 ReAct 循环中，上下文构造器自动将这些新工具的完整 Schema 动态追加到大模型的可见工具列表；
- 从而优雅地实现了“按需加载、渐进暴露、零废 Token”的工业级工具调度体验。
"""

from __future__ import annotations

import json
from typing import Any

from simpleclaw.tools.base import Tool, ToolResult
from simpleclaw.tools.catalog import (
    ToolAvailabilityState,
    ToolCatalog,
    ToolDescriptor,
    ToolExposureState,
)


class ToolSearchTool(Tool):
    """工具动态检索工具：检索隐藏的延后工具并将匹配项暴露给大模型"""

    # 工具唯一标识
    name = "tool_search"
    
    # 引导 LLM 何时调用该工具的详细说明
    description = (
        "Search for currently hidden tools by capability. Use this when the "
        "needed capability is not directly available in the visible tool list."
    )
    
    # 参数 Schema
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Capability or task to search for.",
            },
            "max_results": {
                "type": "integer",
                "description": "Maximum number of tools to return.",
                "minimum": 1,
                "maximum": 20,
                "default": 8,
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    # 特殊标识：必须常驻在初始可见工具列表中，绝不能被延迟加载（否则形成死锁）
    always_load = True
    should_defer = False
    
    # 工具分类：运行时治理工具
    tool_category = "runtime_governance"
    search_hint = "discover hidden deferred tools and expose their schemas"
    
    # 属性声明：只读非破坏性，支持并发执行，无需人工审批
    read_only = False  # 因其会修改暴露状态，语义上非纯粹只读
    destructive = False
    concurrency_safe = True
    requires_approval = False

    def __init__(
        self,
        catalog: ToolCatalog,
        exposure_state: ToolExposureState,
        availability_state: ToolAvailabilityState | None = None,
    ) -> None:
        """初始化工具搜索器

        Args:
            catalog: 工具全量元数据目录（存放所有工具的描述与特征）
            exposure_state: 工具动态暴露状态追踪器（维护当前轮次已向 LLM 暴露的工具列表）
            availability_state: 工具环境可用性状态（过滤当前环境不支持或被管理员禁用的工具）
        """
        self._catalog = catalog
        self._exposure_state = exposure_state
        self._availability_state = availability_state or ToolAvailabilityState()

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """清洗并约束入参范围：将搜索词去除首尾空格，将 max_results 限制在 [1, 20] 区间内"""
        normalized = dict(params)
        normalized["query"] = str(normalized.get("query") or "").strip()
        try:
            max_results = int(normalized.get("max_results") or 8)
        except Exception:
            max_results = 8
        normalized["max_results"] = min(20, max(1, max_results))
        return normalized

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        """校验入参：搜索词 query 不能为空"""
        if not str(params.get("query") or "").strip():
            return ["query is required"]
        return []

    async def execute(self, query: str, max_results: int = 8) -> ToolResult:
        """执行工具检索并将结果动态注入暴露状态

        Args:
            query: 搜索关键词或意图描述（如 "发送邮件", "查询订单"）
            max_results: 返回结果上限（默认 8）

        Returns:
            包含搜索命中工具摘要与暴露版本号的 ToolResult
        """
        # 1. 结合可用性状态过滤出当前环境中合法的候选工具名
        candidates = [
            descriptor.name
            for descriptor in self._catalog.descriptors()
            if self._availability_state.is_eligible(descriptor.name)
        ]
        
        # 2. 在延后工具集合中根据 query 进行匹配检索
        matches = self._catalog.search(
            query,
            max_results=max_results,
            only_deferred=True,
            candidates=candidates,
        )
        names = [descriptor.name for descriptor in matches]
        
        # 3. 核心机制：将命中的工具标记为已发现，更新 exposure_state 版本号
        # 下一轮推理循环开始时，ContextBuilder 会检测到新发现的工具并将其注入 Schema
        newly_discovered = self._exposure_state.discover(*names)
        
        # 4. 返回标准化的 JSON 结果，给大模型即时反馈发现的工具概况
        return ToolResult(
            content=json.dumps(
                {
                    "ok": True,
                    "action": "tool_search",
                    "query": query,
                    "found": len(matches),
                    "discovered_tools": names,
                    "newly_discovered_tools": newly_discovered,
                    "tools": [_tool_summary(descriptor) for descriptor in matches],
                    "exposure_version": self._exposure_state.version,
                },
                ensure_ascii=False,
            )
        )


def _tool_summary(descriptor: ToolDescriptor) -> dict[str, Any]:
    """提取工具关键元数据摘要，构造轻量级卡片返回给大模型"""
    return {
        "name": descriptor.name,
        "description": descriptor.description,
        "category": descriptor.tool_category,
        "risk_level": descriptor.risk_level,
        "read_only": descriptor.read_only,
        "destructive": descriptor.destructive,
        "requires_approval": descriptor.requires_approval,
    }
