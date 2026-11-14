"""
【MemoryLedger 账本存储协议与内存实现 (Memory Ledger Store & In-Memory Store)】

================================================================================
【设计背景与工业级实践】
在企业级 Agent 架构中,记忆提取并不是一个单向不可逆的操作,而是包含状态流转与离线消费的复杂生命周期:
1. `create_ledger`: 当上下文滑窗滑动、截断丢弃了一批历史消息时,框架立刻生成一条初始记录,
   状态为 `queued`,并将被截断的消息切片暂存下来。
2. `update_ledger`: 提取 Worker 异步接单,将状态推进为 `extracting`,模型处理完毕后写入
   `memory_before`、`memory_after` 与 `memory_actions`,最后标记 `status="applied", completed=True`。
3. `list_dream_pending`: 后台离线梦境沉淀引擎(Dream Engine)在夜间轮询拉取所有 `dream_status="pending"`
   的账本进行深度知识提纯。

本模块通过抽象协议 `MemoryLedgerStore`,将具体的存储介质(如 PostgreSQL 关系表)与框架核心彻底解耦,
并提供开箱即用的纯内存参考实现 `InMemoryMemoryLedgerStore` 用于单元测试和轻量运行。
"""

from __future__ import annotations

from typing import Any, Protocol

from simpleclaw.memory.ledger import (
    MemoryLedgerDreamStatus,
    MemoryLedgerRecord,
    MemoryLedgerStatus,
    MemorySnapshot,
    now_ms,
)


class MemoryLedgerStore(Protocol):
    """记忆因果账本的持久化契约接口 (Persistence Protocol Contract)。

    定义了账本生命周期管理中必须具备的核心 CRUD 与梦境队列消费方法。
    """

    async def create_ledger(self, record: MemoryLedgerRecord) -> MemoryLedgerRecord:
        """持久化保存一条新生成的记忆因果账本记录。"""
        ...

    async def get_ledger(self, ledger_id: str) -> MemoryLedgerRecord | None:
        """根据账本主键 ID 查询记录详情。若不存在返回 None。"""
        ...

    async def update_ledger(
        self,
        ledger_id: str,
        *,
        status: MemoryLedgerStatus | None = None,
        runtime_task_id: str | None = None,
        trace_id: str | None = None,
        memory_before: MemorySnapshot | None = None,
        memory_actions: list[dict[str, Any]] | None = None,
        memory_after: MemorySnapshot | None = None,
        business_snapshot: dict[str, Any] | None = None,
        dream_status: MemoryLedgerDreamStatus | None = None,
        last_error: str | None = None,
        metadata: dict[str, Any] | None = None,
        completed: bool = False,
    ) -> MemoryLedgerRecord | None:
        """增量/部分更新(Patch Update)账本的状态、快照、动作与错误信息。

        【参数详解】:
            ledger_id (str): 目标账本主键 ID。
            status (MemoryLedgerStatus | None): 推进账本主状态。
            runtime_task_id (str | None): 关联异步任务流水号。
            trace_id (str | None): 关联分布式链路追踪 ID。
            memory_before (MemorySnapshot | None): 记录提炼前记忆快照。
            memory_actions (list[dict[str, Any]] | None): 记录具体的原子修改动作。
            memory_after (MemorySnapshot | None): 记录提炼后记忆快照。
            business_snapshot (dict[str, Any] | None): 外部业务系统瞬间快照。
            dream_status (MemoryLedgerDreamStatus | None): 推进梦境消费状态。
            last_error (str | None): 记录最后一次异常信息。
            metadata (dict[str, Any] | None): 增量合并元数据。
            completed (bool): 若为 True,自动打上当前完结时间戳 `completed_at_ms`。
        """
        ...

    async def list_dream_pending(
        self,
        *,
        tenant_key: str | None = None,
        source: str | None = None,
        limit: int = 20,
    ) -> list[MemoryLedgerRecord]:
        """批量拉取待梦境反思系统深度加工(`dream_status == "pending"`)的账本列表。

        【参数】:
            tenant_key (str | None): 租户隔离过滤键。
            source (str | None): 来源模块过滤键(如 "main")。
            limit (int): 最大批量获取条数(默认 20 条)。
        """
        ...


class InMemoryMemoryLedgerStore:
    """基于进程内内存字典的账本存储实现 (In-Memory Store)。

    【设计特点】:
    - 内部使用 `dict[str, MemoryLedgerRecord]` 存储。
    - 专用于单元测试、本地调试与无需复杂数据库运维的单机部署。
    - 严格保证 `updated_at_ms` 与 `completed_at_ms` 时间戳自洽递增。
    """

    def __init__(self) -> None:
        # 内存字典: {ledger_id: MemoryLedgerRecord}
        self.records: dict[str, MemoryLedgerRecord] = {}

    async def create_ledger(self, record: MemoryLedgerRecord) -> MemoryLedgerRecord:
        """保存账本,自动刷新其最后更新时间戳。"""
        record.updated_at_ms = now_ms()
        self.records[record.ledger_id] = record
        return record

    async def get_ledger(self, ledger_id: str) -> MemoryLedgerRecord | None:
        """根据账本 ID 查询记录。若不存在安全返回 None。"""
        return self.records.get(ledger_id)

    async def update_ledger(
        self,
        ledger_id: str,
        *,
        status: MemoryLedgerStatus | None = None,
        runtime_task_id: str | None = None,
        trace_id: str | None = None,
        memory_before: MemorySnapshot | None = None,
        memory_actions: list[dict[str, Any]] | None = None,
        memory_after: MemorySnapshot | None = None,
        business_snapshot: dict[str, Any] | None = None,
        dream_status: MemoryLedgerDreamStatus | None = None,
        last_error: str | None = None,
        metadata: dict[str, Any] | None = None,
        completed: bool = False,
    ) -> MemoryLedgerRecord | None:
        """更新账本记录的指定字段。

        若记录不存在直接返回 None;若指定了 completed=True 则自动填充当前毫秒时间戳。
        """
        record = self.records.get(ledger_id)
        if record is None:
            return None
        if status is not None:
            record.status = status
        if runtime_task_id is not None:
            record.runtime_task_id = runtime_task_id
        if trace_id is not None:
            record.trace_id = trace_id
        if memory_before is not None:
            record.memory_before = memory_before
        if memory_actions is not None:
            record.memory_actions = memory_actions
        if memory_after is not None:
            record.memory_after = memory_after
        if business_snapshot is not None:
            record.business_snapshot = business_snapshot
        if dream_status is not None:
            record.dream_status = dream_status
        if last_error is not None:
            record.last_error = last_error
        if metadata is not None:
            record.metadata.update(metadata)
        if completed:
            record.completed_at_ms = now_ms()
        record.updated_at_ms = now_ms()
        return record

    async def list_dream_pending(
        self,
        *,
        tenant_key: str | None = None,
        source: str | None = None,
        limit: int = 20,
    ) -> list[MemoryLedgerRecord]:
        """按创建时间正序拉取等待梦境处理的账本队列 (FIFO 先进先出队列)。"""
        rows = [
            record
            for record in self.records.values()
            if record.dream_status == "pending"
            and (tenant_key is None or record.tenant_key == tenant_key)
            and (source is None or record.source == source)
        ]
        # 按创建时间升序排列(先产生的记忆账本先被梦境消费)
        rows.sort(key=lambda r: r.created_at_ms)
        return rows[:max(0, limit)]
