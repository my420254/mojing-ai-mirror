"""
【MemoryLedger 记忆因果审计账本协议 (Memory Ledger Protocol)】

================================================================================
【核心设计理念: 每一条记忆都必须有源可溯 (Causal Auditing)】
在传统 AI Agent 系统中,记忆提取往往是一个黑盒动作:
- 为什么模型记住了"用户容易长痘"?
- 究竟是哪一句对话推导出来的?
- 提取发生在那一次上下文滑窗截断时?
- 提取前后,原有的记忆库长什么样?新增了哪些,删除了哪些?

MemoryLedger(记忆账本)借鉴了现代金融会计系统中的「复式记账法」与数据库的「WAL(预写式日志)」思想:
1. 「因果链路完整记录」:
   记录触发时机(trigger_type: 滑窗压缩、手动、梦境反思等)、被丢弃的原始上下文切片(source_chunk)、
   被提取时的起始与截止消息序号(message_seq_start/end)。
2. 「前后快照对比 (Diffability)」:
   通过 `memory_before` 与 `memory_after` 拍摄记忆快照,通过 `memory_actions` 记录原子改动列表
   (例如 `{"action": "add", "key": "allergy.alcohol", "content": "..."}`),
   一旦发生误提取,可以精确执行反向回滚(Rollback)!
3. 「离线梦境深度加工 (Dream Pipeline)」:
   通过 `dream_status` 标记,将该条账本纳入异步梦境分析队列。在夜间闲时,
   后台 Worker 会对近期生成的数十条账本进行二次全局归纳、去重化简与逻辑冲突审查。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

# ------------------------------------------------------------------------------
# 状态与触发源枚举定义 (Literal Enums)
# ------------------------------------------------------------------------------

# 账本自身生命周期状态 (MemoryLedgerStatus):
# - "queued": 账本记录已生成,等待后台提取任务消费。
# - "extracting": 正在调用大模型进行上下文压缩与记忆提取。
# - "applied": 提取完成,提炼出的新记忆已经成功 Upsert 写入 Memory 终态存储。
# - "failed": 提取过程报错(如模型超时、JSON 格式解析崩溃)。
# - "skipped": 经过评估,被丢弃的文本全部为寒暄废话,无需提取任何长期记忆,安全跳过。
MemoryLedgerStatus = Literal[
    "queued",
    "extracting",
    "applied",
    "failed",
    "skipped",
]

# 梦境异步沉淀加工状态 (MemoryLedgerDreamStatus):
# - "pending": 等待夜间或空闲时由 Dream Engine 深度反思处理。
# - "not_needed": 纯琐碎流水,标记为不需要梦境深加工。
# - "candidate": 已被筛选为具有深度升华价值的高价值候选记录。
# - "reviewed": 已由专家审查或次级审核 Agent 校验通过。
# - "applied": 梦境升华提炼的新知识已正式入库。
# - "failed": 梦境加工过程异常。
MemoryLedgerDreamStatus = Literal[
    "pending",
    "not_needed",
    "candidate",
    "reviewed",
    "applied",
    "failed",
]

# 触发该账本生成的动力源 (MemoryLedgerTrigger):
# - "context_compression": 上下文即将超出 Token 阈值,滑窗截断丢弃旧消息时触发。
# - "in_turn_compression": 轮次内实时压缩触发。
# - "manual": 由管理员、运营人员或用户显式触发记忆沉淀。
# - "dream": 由后台离线梦境反思系统自行衍生触发。
# - "external": 外部微服务或外部系统数据同步触发。
MemoryLedgerTrigger = Literal[
    "context_compression",
    "in_turn_compression",
    "manual",
    "dream",
    "external",
]


def now_ms() -> int:
    """获取当前 UNIX 毫秒时间戳。"""
    return int(time.time() * 1000)


def make_memory_ledger_id() -> str:
    """生成带有 `memledger_` 明确业务前缀的全局唯一账本 ID。"""
    return f"memledger_{uuid.uuid4().hex}"


@dataclass(slots=True)
class MemorySnapshot:
    """特定时间点下的记忆状态快照容器 (Memory Snapshot)。

    【设计意义】:
    在提取记忆之前拍一张照片(`memory_before`),在提取后并写入后拍一张照片(`memory_after`)。
    系统可以清晰计算出本次提取带来的确切知识增量(Delta),也是支撑记忆回滚与因果追责的关键。

    【属性详解】:
        items (list[dict[str, Any]]):
            【作用】拍摄快照时包含的所有记忆条目字典列表。
        metadata (dict[str, Any]):
            【作用】拍摄快照时的元数据(如总条目数、总字符数等)。
    """

    items: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """将数据对象序列化为普通字典。"""
        return asdict(self)


@dataclass(slots=True)
class MemoryLedgerRecord:
    """单次记忆提取或归纳整合的完整因果账本记录 (Memory Ledger Record)。

    【核心属性全景解析】:
        tenant_key (str):
            【作用】多租户隔离键。
        session_key (str):
            【作用】对话会话隔离键。
        source (str):
            【作用】账本来源标识(默认 "main" 表示主会话,亦可是 "device", "subagent" 等)。
        trigger_type (MemoryLedgerTrigger):
            【作用】触发原因("context_compression" 等)。
        status (MemoryLedgerStatus):
            【作用】账本流转状态("queued" -> "extracting" -> "applied")。
        ledger_id (str):
            【作用】账本主键 ID,自动生成,带 `memledger_` 前缀。
        runtime_task_id (str | None):
            【作用】关联的后台异步 Durable 任务 ID(若是走异步队列提取)。
        trace_id (str | None):
            【作用】全链路分布式追踪链路 ID(如 OpenTelemetry 规范)。

        message_seq_start (int | None):
            【作用】被压缩/被提取的消息起始序号(Sequence Number)。
        message_seq_end (int | None):
            【作用】被压缩/被提取的消息截止序号。
        last_consolidated_from (int | None):
            【作用】归并前的游标起点。
        last_consolidated_to (int | None):
            【作用】归并前的游标终点。
        dropped_count (int):
            【作用】本次因为滑窗超长而从上下文丢弃的历史消息条数。
        tokens_before (int | None):
            【作用】压缩提取前的上下文 Token 估算量。
        tokens_after (int | None):
            【作用】压缩提取后的上下文 Token 估算量。
        source_chunk_hash (str | None):
            【作用】被丢弃的原始文本切片的 SHA-256 哈希值,用于防重提幂等性校验。

        source_chunk (list[dict[str, Any]] | None):
            【作用】被丢弃的原始历史消息完整副本(深备份,防止上下文被截断后原始信息彻底湮灭)。
        memory_before (MemorySnapshot | None):
            【作用】提炼前当下的记忆快照。
        memory_actions (list[dict[str, Any]] | None):
            【作用】本次操作执行的增删改原子行为列表(如 `[{"op": "set", "key": "user.name", "val": "张三"}]`)。
        memory_after (MemorySnapshot | None):
            【作用】提炼完成后的最新记忆快照。
        business_snapshot (dict[str, Any] | None):
            【作用】发生提取瞬间的外部业务系统快照(如用户当前的肤质档案、设备当前状态)。

        dream_status (MemoryLedgerDreamStatus):
            【作用】夜间离线梦境提炼队列状态(默认 "pending")。
        last_error (str | None):
            【作用】若失败,记录最后一次报错堆栈信息。
        metadata (dict[str, Any]):
            【作用】附加扩展元数据。
        created_at_ms (int):
            【作用】记录创建时间(毫秒)。
        updated_at_ms (int):
            【作用】记录最后更新时间(毫秒)。
        completed_at_ms (int | None):
            【作用】记录提取成功完结的时间戳(毫秒)。
    """

    tenant_key: str
    session_key: str
    source: str = "main"
    trigger_type: MemoryLedgerTrigger = "context_compression"
    status: MemoryLedgerStatus = "queued"
    ledger_id: str = field(default_factory=make_memory_ledger_id)
    runtime_task_id: str | None = None
    trace_id: str | None = None

    # 消息序号与压缩统计
    message_seq_start: int | None = None
    message_seq_end: int | None = None
    last_consolidated_from: int | None = None
    last_consolidated_to: int | None = None
    dropped_count: int = 0
    tokens_before: int | None = None
    tokens_after: int | None = None
    source_chunk_hash: str | None = None

    # 数据快照与变更明细
    source_chunk: list[dict[str, Any]] | None = None
    memory_before: MemorySnapshot | None = None
    memory_actions: list[dict[str, Any]] | None = None
    memory_after: MemorySnapshot | None = None
    business_snapshot: dict[str, Any] | None = None

    # 梦境离线治理与生命周期时间戳
    dream_status: MemoryLedgerDreamStatus = "pending"
    last_error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at_ms: int = field(default_factory=now_ms)
    updated_at_ms: int = field(default_factory=now_ms)
    completed_at_ms: int | None = None

    @property
    def input_cursor(self) -> str:
        """获取本账本消费的输入数据区间游标 (Input Cursor)。

        【业务价值】:
        在断点续传、离线分析与数据幂等性校验时,快速获取形如 `"10:25"` (代表第10条到第25条消息)
        的简洁范围字符串。若无连续序号则兜底返回账本 ID。
        """
        if self.last_consolidated_from is not None and self.last_consolidated_to is not None:
            return f"{self.last_consolidated_from}:{self.last_consolidated_to}"
        if self.message_seq_start is not None and self.message_seq_end is not None:
            return f"{self.message_seq_start}:{self.message_seq_end}"
        return self.ledger_id

    def to_dict(self) -> dict[str, Any]:
        """将数据对象序列化为普通字典。"""
        return asdict(self)
