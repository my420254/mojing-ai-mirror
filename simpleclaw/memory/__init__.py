"""
【SimpleClaw 记忆与账本模块 (Memory & Memory Ledger Module)】

================================================================================
【设计背景与架构价值】
在生产级 AI Agent 架构中,长效记忆(Long-Term Memory)是实现个性化、连续性服务的基石。
然而,传统的记忆系统往往面临两大硬伤:
1. 「因果黑盒与不可审计」: 传统系统把提取的记忆直接丢入向量库或关系型数据库,
   一旦发生记忆错误(如把用户的过敏史记错),根本无法排查这句记忆是从哪一轮对话、
   由哪个模型版本、因何种触发条件生成的。
2. 「主从链路阻塞」: 在对话主流程中让大模型提取总结记忆,会导致用户等待白白增加 3~5 秒。

================================================================================
【SimpleClaw 的解耦设计】
本模块创新性地将记忆系统拆分为两个正交分层:
1. 终态实体层 (Memory / MemoryItem):
   - 关注「读路径(热路径)」: 毫秒级查询当前最相关的长期记忆,拼接注入 System Prompt。
   - 包含面向接口的抽象基类 `Memory`,以及基于内存字典的轻量实现 `SessionMemory`。
2. 因果审计账本层 (MemoryLedgerRecord / MemoryLedgerStore):
   - 关注「写路径(冷路径)」与「可解释性」: 记录每一次记忆提取的因果链条(Causal Chain)。
   - 记录滑动窗口丢弃的原始消息切片(source_chunk)、提取前的记忆快照(memory_before)、
     执行的具体原子动作(memory_actions: add/update/delete)以及提取后的快照(memory_after)。
   - 为后台异步「梦境沉淀机制 (Dream Engine)」提供待消费任务队列(`dream_status="pending"`),
     在深夜或空闲时进行深层次反思、去重、升华与知识图谱构建。
"""

from simpleclaw.memory.base import Memory, MemoryItem
from simpleclaw.memory.ledger import (
    MemoryLedgerDreamStatus,
    MemoryLedgerRecord,
    MemoryLedgerStatus,
    MemoryLedgerTrigger,
    MemorySnapshot,
)
from simpleclaw.memory.ledger_store import InMemoryMemoryLedgerStore, MemoryLedgerStore
from simpleclaw.memory.session import SessionMemory

__all__ = [
    # 终态记忆抽象与会话级内存实现
    "Memory",
    "MemoryItem",
    "SessionMemory",
    # 记忆因果审计账本协议与快照
    "MemoryLedgerDreamStatus",
    "MemoryLedgerRecord",
    "MemoryLedgerStatus",
    "MemoryLedgerStore",
    "MemoryLedgerTrigger",
    "MemorySnapshot",
    # 账本存储的轻量测试实现
    "InMemoryMemoryLedgerStore",
]
