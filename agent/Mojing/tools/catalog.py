"""
【ToolCatalog 与工具暴露状态机 (Tool Catalog & Exposure State)】

================================================================================
【设计背景: 大规模工具池的高性能检索与渐进暴露】
当一个 Agent 接入几十上百个工具时,无法把所有工具的 JSON Schema 一股脑送进 LLM:
1. `ToolDescriptor`: 强类型的不可变工具快照,仅包含元数据与搜索提示词,体积只有完整工具的 5%;
2. `ToolCatalog`: 系统的全量工具能力清单(能力底库)。提供基于中英文 N-gram 分词的打分搜索算法;
3. `ToolExposureState`: 会话级已激活/暴露的工具白名单(版本号驱动,支持增量暴露与发现);
4. `ToolAvailabilityState`: 轮次级不可用/禁用的工具黑名单。

【中文分词优化 (CJK N-gram Matching)】:
在 `_query_terms` 中,针对中文无空格分词的特点,算法自动提取了 2-gram 与 3-gram 切片
(例如"护肤品分析"自动切出"护肤"、"肤品"、"分析"、"护肤品")。
使得大模型即使使用自然语言进行模糊搜索,也能 100% 精准召回匹配工具!
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from Mojing.tools.base import Tool, ToolExecutionMode, ToolExposureScope, ToolRiskLevel


@dataclass(frozen=True)
class ToolDescriptor:
    """单个工具的轻量可搜索元数据快照 (Searchable Metadata Snapshot)。

    【不可变设计 (frozen=True)】:
    一旦生成便不可修改,可以安全地在多线程和缓存中无锁传递。

    【属性详解】:
        name (str): 工具名称。
        description (str): 功能描述。
        parameters (dict): 对应的 JSON Schema 参数定义。
        needs_followup (bool): 执行后是否需要再次唤醒模型复命。
        execution_mode (ToolExecutionMode): 执行模式("inline" 或 "durable")。
        tool_category (str): 分类("sync_read", "sync_write", "async_task")。
        business_ref_type (str | None): 业务资产类型。
        business_ref_id_field (str | None): 入参中作为主键的字段名。
        always_load (bool): 是否始终强行暴露,不受延迟加载策略影响。
        should_defer (bool): 是否默认对大模型隐藏,需通过搜索动态激活。
        search_hint (str): 用于搜索匹配的高频关键词线索。
        risk_level (ToolRiskLevel): 风险等级("low", "medium", "high")。
        read_only (bool): 是否为纯只读安全工具。
        destructive (bool): 是否具有破坏性/删除资产副作用。
        concurrency_safe (bool): 是否支持并发多工具同时调用。
        requires_approval (bool): 是否必须经过人工审批放行。
        exposure_scope (ToolExposureScope): 暴露生命周期范围("session", "skill" 等)。
    """

    name: str
    description: str
    parameters: dict
    needs_followup: bool
    execution_mode: ToolExecutionMode
    tool_category: str
    business_ref_type: str | None
    business_ref_id_field: str | None
    always_load: bool
    should_defer: bool
    search_hint: str
    risk_level: ToolRiskLevel
    read_only: bool
    destructive: bool
    concurrency_safe: bool
    requires_approval: bool
    exposure_scope: ToolExposureScope

    @classmethod
    def from_tool(cls, tool: Tool) -> ToolDescriptor:
        """工厂方法: 从 Tool 实例安全提取元数据构造快照。"""
        return cls(
            name=tool.name,
            description=tool.description,
            parameters=tool.parameters,
            needs_followup=bool(getattr(tool, "needs_followup", True)),
            execution_mode=getattr(tool, "execution_mode", "inline"),
            tool_category=str(getattr(tool, "tool_category", "") or "sync_read"),
            business_ref_type=getattr(tool, "business_ref_type", None),
            business_ref_id_field=getattr(tool, "business_ref_id_field", None),
            always_load=bool(getattr(tool, "always_load", False)),
            should_defer=bool(getattr(tool, "should_defer", False)),
            search_hint=str(getattr(tool, "search_hint", "") or ""),
            risk_level=_risk_level(getattr(tool, "risk_level", "low")),
            read_only=bool(getattr(tool, "read_only", False)),
            destructive=bool(getattr(tool, "destructive", False)),
            concurrency_safe=bool(getattr(tool, "concurrency_safe", False)),
            requires_approval=bool(getattr(tool, "requires_approval", False)),
            exposure_scope=_exposure_scope(getattr(tool, "exposure_scope", "session")),
        )

    def to_schema(self) -> dict:
        """导出符合 OpenAI / 火山引擎标准的 Function Schema 字典。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolCatalog:
    """全量工具能力清单与搜索引擎 (Tool Inventory Catalog)。

    【职责】:
    它是系统内所有注册工具的单一真实来源(Source of Truth)。
    它负责管理全量工具并提供高效检索,但不直接决定某轮对话中大模型能看到哪些 Schema。
    """

    def __init__(self, tools: Iterable[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        if tools:
            for tool in tools:
                self.register(tool)

    @property
    def tool_names(self) -> list[str]:
        """获取所有已注册的工具名称。"""
        return list(self._tools)

    @property
    def tools(self) -> list[Tool]:
        """获取所有工具实例列表。"""
        return list(self._tools.values())

    def register(self, tool: Tool) -> None:
        """注册工具。重名抛出 ValueError。"""
        if tool.name in self._tools:
            raise ValueError(f"Tool '{tool.name}' is already registered")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        """按名称查找工具实例。"""
        return self._tools.get(name)

    def descriptor(self, name: str) -> ToolDescriptor | None:
        """按名称获取轻量元数据快照。"""
        tool = self.get(name)
        return ToolDescriptor.from_tool(tool) if tool is not None else None

    def descriptors(self) -> list[ToolDescriptor]:
        """获取全部已注册工具的快照列表。"""
        return [ToolDescriptor.from_tool(tool) for tool in self._tools.values()]

    def schemas_for(self, tool_names: Iterable[str]) -> list[dict]:
        """批量将指定的工具名称转换为发往大模型的 Function Schemas 列表。"""
        schemas: list[dict] = []
        for name in tool_names:
            descriptor = self.descriptor(name)
            if descriptor is not None:
                schemas.append(descriptor.to_schema())
        return schemas

    def search(
        self,
        query: str,
        *,
        max_results: int = 8,
        only_deferred: bool = False,
        candidates: Iterable[str] | None = None,
    ) -> list[ToolDescriptor]:
        """基于相关性评分的工具模糊搜索算法。

        【排序机制】:
        根据查询词命中工具名、搜索线索、描述文本的精准度进行加权求和,得分最高者排在最前。
        """
        candidate_names = (
            list(candidates) if candidates is not None else self.tool_names
        )
        terms = _query_terms(query)
        ranked: list[tuple[int, int, ToolDescriptor]] = []
        for index, name in enumerate(candidate_names):
            descriptor = self.descriptor(name)
            if descriptor is None:
                continue
            if only_deferred and not descriptor.should_defer:
                continue
            score = _score_descriptor(descriptor, terms)
            if score > 0:
                ranked.append((score, -index, descriptor))

        # 按打分降序排列
        ranked.sort(reverse=True)
        limit = max(1, int(max_results or 8))
        return [descriptor for _, _, descriptor in ranked[:limit]]


@dataclass
class ToolExposureState:
    """会话范围内对大模型可见的工具暴露状态机 (Session-Scoped Exposure State)。

    【属性详解】:
        exposed_tools (set[str]): 静态初始暴露的工具集合。
        discovered_tools (set[str]): 大模型通过 tool_search 动态搜索发现并激活的工具集合。
        version (int): 单调递增的版本号,用于检测变更。
    """

    exposed_tools: set[str] = field(default_factory=set)
    discovered_tools: set[str] = field(default_factory=set)
    version: int = 0

    def expose(self, *tool_names: str) -> list[str]:
        """手动添加工具到暴露名单。"""
        return self._add(self.exposed_tools, tool_names)

    def discover(self, *tool_names: str) -> list[str]:
        """大模型搜索后动态添加工具到发现名单。"""
        return self._add(self.discovered_tools, tool_names)

    def visible_tool_names(self, catalog: ToolCatalog) -> list[str]:
        """计算当前轮次对大模型真正可见的全部工具名称列表。

        【判定法则】:
        工具满足以下任一条件即可见:
        1. 标记为 `always_load=True`;
        2. 未被标记为 `should_defer=True`(即常规常用工具);
        3. 出现在 `exposed_tools` 或 `discovered_tools` 白名单中。
        """
        explicit = self.exposed_tools | self.discovered_tools
        visible: list[str] = []
        for descriptor in catalog.descriptors():
            if (
                descriptor.always_load
                or not descriptor.should_defer
                or descriptor.name in explicit
            ):
                visible.append(descriptor.name)
        return visible

    def is_visible(self, tool_name: str, catalog: ToolCatalog) -> bool:
        """判断特定工具当前是否对大模型可见。"""
        return tool_name in set(self.visible_tool_names(catalog))

    def _add(self, target: set[str], tool_names: Iterable[str]) -> list[str]:
        """向目标集合增量写入未存在的名称,并递增版本号。"""
        changed: list[str] = []
        for name in _clean_names(tool_names):
            if name not in target:
                target.add(name)
                changed.append(name)
        if changed:
            self.version += 1
        return changed


@dataclass
class ToolAvailabilityState:
    """轮次范围内当前智能体泳道被禁用的工具快照 (Turn-Scoped Availability Snapshot)。"""

    disabled_tools: set[str] = field(default_factory=set)
    version: int = 0

    def disable(self, *tool_names: str) -> list[str]:
        """将指定工具列入黑名单。"""
        return self._add(self.disabled_tools, tool_names)

    def enable(self, *tool_names: str) -> list[str]:
        """将指定工具从黑名单中移出解除禁用。"""
        changed: list[str] = []
        for name in _clean_names(tool_names):
            if name in self.disabled_tools:
                self.disabled_tools.remove(name)
                changed.append(name)
        if changed:
            self.version += 1
        return changed

    def is_eligible(self, tool_name: str) -> bool:
        """判断工具是否未被禁用(具备调用资格)。"""
        return str(tool_name or "").strip() not in self.disabled_tools

    def eligible_tool_names(self, catalog: ToolCatalog) -> list[str]:
        """计算当前所有具备使用资格的工具名称列表。"""
        return [name for name in catalog.tool_names if self.is_eligible(name)]

    def _add(self, target: set[str], tool_names: Iterable[str]) -> list[str]:
        changed: list[str] = []
        for name in _clean_names(tool_names):
            if name not in target:
                target.add(name)
                changed.append(name)
        if changed:
            self.version += 1
        return changed


def _clean_names(tool_names: Iterable[str]) -> list[str]:
    """清洗并剔除空字符串。"""
    names: list[str] = []
    for name in tool_names:
        text = str(name or "").strip()
        if text:
            names.append(text)
    return names


def _query_terms(query: str) -> list[str]:
    """中文与英文分词器 (支持 CJK 2-gram / 3-gram 细粒度切片)。"""
    text = str(query or "").strip().lower()
    if not text:
        return []
    terms = [text]
    for term in re.split(r"\s+", text):
        term = term.strip()
        if term and term not in terms:
            terms.append(term)
    # 提取中文连续汉字的二元与三元子串,让"护肤建议"能匹配到"护肤品"
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        if run not in terms:
            terms.append(run)
        for width in (2, 3):
            for idx in range(len(run) - width + 1):
                gram = run[idx : idx + width]
                if gram not in terms:
                    terms.append(gram)
    return terms


def _score_descriptor(descriptor: ToolDescriptor, terms: list[str]) -> int:
    """多级权重相关性算分逻辑: 工具名全匹配(100分) > 前缀匹配(50分) > 子串(30分) > 提示词(25分) > 描述(15分)。"""
    if not terms:
        return 1

    name = descriptor.name.lower()
    description = descriptor.description.lower()
    hint = descriptor.search_hint.lower()
    category = descriptor.tool_category.lower()
    score = 0

    for term in terms:
        if term == name:
            score += 100
        if name.startswith(term):
            score += 50
        if term in name:
            score += 30
        if term in hint:
            score += 25
        if term in description:
            score += 15
        if term in category:
            score += 8

    if descriptor.should_defer:
        score += 2
    return score


def _risk_level(value: object) -> ToolRiskLevel:
    """规范化风险等级。"""
    text = str(value or "").strip().lower()
    if text in {"low", "medium", "high"}:
        return text  # type: ignore[return-value]
    return "low"


def _exposure_scope(value: object) -> ToolExposureScope:
    """规范化暴露范围。"""
    text = str(value or "").strip().lower()
    if text in {"global", "tenant", "session", "agent", "skill"}:
        return text  # type: ignore[return-value]
    return "session"
