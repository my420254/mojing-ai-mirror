"""
【SimpleClaw 任务治理框架 (WorkItem Governance Module)】

================================================================================
【设计背景与大厂痛点】
在传统的 Agent (如简单的 ReAct 循环或 LangChain Agent) 中,大模型处理多轮复杂长任务
经常遇到三大致命痛点:
1. 「任务幻觉与假完成」: 模型自以为完成了任务(在自然语言里信誓旦旦说"已办好"),
   实际上底层工具报错或根本没调用,缺乏客观、可审计的履约证据 (Evidence)。
2. 「上下文丢失与步骤迷失」: 长达数十轮的对话或偶发网络断连后,模型忘记了已经做到哪一步、
   下一步该干什么,导致重复执行危险操作或中途弃坑。
3. 「缺乏外部管控与干预能力」: 用户或运维无法直观看到当前任务的进度清单(Checklist),
   更无法在任务受阻(blocked)时人工介入或修补。

================================================================================
【核心治理哲学: 状态治理与模型决策解耦】
WorkItem 框架不替大模型做"业务决策",而是建立一套客观透明的「事实账本」:
- 大模型不是凭空思考,而是维护一份清单 (Checklist)。
- 每一个关键里程碑必须附带客观业务证据 (WorkEvidence)。
- 只有证据确凿,任务状态 (WorkItemStatus) 才能流转为 completed。
- 通过 AttentionPacket 机制,将当前任务状态以最轻量的方式注入到每一轮上下文,
  防止长会话遗忘。

================================================================================
【对外导出的核心组件】
1. 协议对象 (Protocol):
   - UserIntentRecord: 用户原始意图记录(目标、约束、预期交付物)
   - WorkItemRecord: 治理任务主记录(状态、优先级、验收标准)
   - ChecklistItem / ChecklistRecord: 局部执行步骤清单
   - ActionEventRecord: 动作审计流水事件
   - WorkEvidenceRecord: 业务履约客观证据(关联数据库ID或异步任务ID)
2. 上下文供给 (Providers):
   - WorkItemPromptProvider: 注入常驻提示词规则,教模型何时该建单、何时不要滥用建单
   - WorkItemAttentionProvider: 在最新一轮对话前浮动注入当前进行中的任务进度与待办清单
3. 存储抽象 (Store):
   - WorkItemStore: 状态存储标准协议接口
   - InMemoryWorkItemStore: 进程内开发/测试用线程安全存储实现
"""

from simpleclaw.workitem.attention import WorkItemAttentionProvider
from simpleclaw.workitem.prompt import WorkItemPromptProvider
from simpleclaw.workitem.protocol import (
    ActionEventRecord,
    ChecklistItem,
    ChecklistItemStatus,
    ChecklistRecord,
    UserIntentRecord,
    WorkEvidenceRecord,
    WorkItemRecord,
    WorkItemRiskLevel,
    WorkItemStatus,
)
from simpleclaw.workitem.store import InMemoryWorkItemStore, WorkItemStore

__all__ = [
    # 动作审计事件与清单
    "ActionEventRecord",
    "ChecklistItem",
    "ChecklistItemStatus",
    "ChecklistRecord",
    # 存储接口与内存实现
    "InMemoryWorkItemStore",
    # 用户意图与履约证据
    "UserIntentRecord",
    "WorkEvidenceRecord",
    # 上下文感知与提示词注入提供者
    "WorkItemAttentionProvider",
    "WorkItemPromptProvider",
    # 任务主实体与枚举定义
    "WorkItemRecord",
    "WorkItemRiskLevel",
    "WorkItemStatus",
    "WorkItemStore",
]
