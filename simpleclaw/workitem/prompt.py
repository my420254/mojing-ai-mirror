"""
【WorkItem 静态提示词提供者 (WorkItem Prompt Provider)】

================================================================================
【设计思路与行业背景】
为什么要在 System Prompt 的稳定前缀中显式注入「WorkItem 治理规则」?
1. 「防工具滥用」: 大模型在没有强约束的情况下,很容易产生极端行为:
   - 极端 A: 用户只说了一句"你好",模型就建了一个 WorkItem,产生大量垃圾数据。
   - 极端 B: 用户要执行长达 5 步的跨轮诊断任务,模型全程脑内推演,不建单也不写步骤,
     导致一旦中途出错无法断点续跑。
2. 「明确责任边界」: 明确告诉模型:
   - 普通闲聊、一次性回答、只读查询 -> 绝对不要建单。
   - 多步骤、有外部副作用、跨轮执行、有验收交付物 -> 必须建单。
   - 严禁假完成: 绝不能因为自己嘴上说做完了就标 completed,必须看证据 (Evidence)。
3. 「利用大模型前缀缓存 (Prompt Cache)」:
   本类实现的是 `collect_stable_prompt`,属于静态不变量提示词。注入在提示词的最前部,
   能够被云厂商(如火山引擎/OpenAI) 100% 命中前缀缓存,实现零额外推理计费与超快首字延迟。
"""

from __future__ import annotations

from dataclasses import dataclass

from simpleclaw.context.providers import ContextBuildContext, PromptSection

# ------------------------------------------------------------------------------
# 治理规则本体 (注入到 System Prompt 中的 Markdown 文本)
# ------------------------------------------------------------------------------
_WORK_ITEM_RULES = """# WorkItem 治理规则

只在任务需要显式状态治理时使用 WorkItem 工具。

当用户提出一个多步骤、可追踪、目标明确的任务，并且任务具有用户可见交付物、外部副作用、跨轮延续、恢复需求，或需要完成证据时，可以创建 WorkItem。

不要为普通聊天、一次性解释、简单只读查询、工具探索，或每一个很小的 checklist 步骤创建 WorkItem。

WorkItem 用于治理任务承诺和执行状态。Checklist 用于记录当前局部执行步骤。Evidence 用于证明任务进展或完成；不能仅因为模型认为任务完成，就把 WorkItem 标记为 completed。

WorkItem 状态不会直接控制你的下一步动作。它只负责保存任务事实，使用户和运行时可以检查、修补、恢复和验证任务。"""


@dataclass(slots=True)
class WorkItemPromptProvider:
    """向 System Prompt 注入 WorkItem 治理规则的提供者。

    【参数说明】:
        source (str):
            【作用】该提示词片段的数据源标识符,默认值为 "work_item_governance_prompt"。
            【意义】用于审计日志、提示词切片来源追踪,以及上下文去重机制。

    【Python 语法特性 slots=True】:
        通过限制类实例只能拥有预先声明的属性,禁止动态绑定 `__dict__`,
        将内存占用减少约 60%,并提升属性访问速度,是大厂高并发微服务框架的标准写法。
    """

    source: str = "work_item_governance_prompt"

    async def collect_stable_prompt(
        self,
        ctx: ContextBuildContext,
    ) -> list[PromptSection]:
        """收集稳定静态提示词切片。

        【参数】:
            ctx (ContextBuildContext):
                【作用】当前轮次的上下文构建环境(包含 tenant_key, session_key, 模型参数等)。
                【注意】此处使用 `del ctx` 显式标明本静态提供者不依赖任何动态会话变量,
                保证输出绝对确定、稳定可缓存。

        【返回值】:
            list[PromptSection]: 包含治理规则文本的提示词切片列表。
        """
        del ctx
        return [PromptSection(content=_WORK_ITEM_RULES, source=self.source)]
