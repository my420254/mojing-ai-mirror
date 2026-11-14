"""
【WorkItem 存储协议与内存实现 (WorkItem Store Protocol & In-Memory Store)】

================================================================================
【设计思路与架构分层】
1. 「面向接口编程 (Protocol-First Architecture)」:
   定义了抽象的 `WorkItemStore` 协议。业务层在生产环境中可以使用 PostgreSQL / Redis
   实现持久化存储,而在本地开发、单元测试、持续集成流水线(CI)中,直接使用 `InMemoryWorkItemStore`。
   业务上层代码对底层是关系型数据库还是内存字典完全无感知!
2. 「高并发与多协程安全 (Thread & Coroutine Safety)」:
   在 Agent 执行过程中,模型可能同时发起多个工具调用,或者外部后台任务同时汇报证据。
   `InMemoryWorkItemStore` 使用了 `asyncio.Lock` 保护所有内部字典的读写操作,
   杜绝脏读、脏写与数据竞争。
3. 「状态生命周期自洽推进」:
   - 当任务由 `open` 状态首次更新 Checklist 时,自动将其隐式激活为 `in_progress`。
   - 当任务终结(变为 `completed`, `failed`, `cancelled`)时,自动记录终结时间戳 `completed_at_ms`。
   - 若任务从终态被重新打回修改,自动将 `completed_at_ms` 抹去,确保任务生命周期逻辑百分百严密。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any, Protocol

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
    make_id,
    now_ms,
)


class WorkItemStore(Protocol):
    """任务治理事实的存储协议接口 (Storage Protocol Interface)。

    任何第三方存储适配器(如 PostgresWorkItemStore, MongoWorkItemStore)只要实现了本协议
    规定的异步方法,就可以无缝接入 SimpleClaw 运行时。
    """

    async def create_user_intent(self, intent: UserIntentRecord) -> UserIntentRecord:
        """持久化保存一条用户意图事实记录。"""
        ...

    async def create_work_item(self, work_item: WorkItemRecord) -> WorkItemRecord:
        """创建并持久化一个全新的 WorkItem 主任务记录。"""
        ...

    async def get_work_item(self, work_item_id: str) -> WorkItemRecord | None:
        """根据任务 ID 查询主任务详情。若不存在返回 None。"""
        ...

    async def update_work_item(
        self,
        work_item_id: str,
        *,
        status: WorkItemStatus | None = None,
        current_summary: str | None = None,
        acceptance_criteria: list[str] | None = None,
        risk_level: WorkItemRiskLevel | None = None,
        priority: int | None = None,
    ) -> WorkItemRecord | None:
        """部分更新(Patch Update)任务的状态、摘要、准则、风险等级或优先级。"""
        ...

    async def update_checklist(
        self,
        work_item_id: str,
        items: list[ChecklistItem],
    ) -> ChecklistRecord | None:
        """全量覆盖更新该任务的局部步骤清单。"""
        ...

    async def get_checklist(self, work_item_id: str) -> ChecklistRecord | None:
        """查询指定任务当前的 Checklist 清单。若尚未初始化返回 None。"""
        ...

    async def record_action_event(
        self,
        event: ActionEventRecord,
    ) -> ActionEventRecord:
        """追加记录一条动作审计事件流水。"""
        ...

    async def list_action_events(
        self,
        work_item_id: str,
        *,
        limit: int = 10,
    ) -> list[ActionEventRecord]:
        """按时间倒序查询指定任务的审计事件流水。"""
        ...

    async def attach_evidence(
        self,
        evidence: WorkEvidenceRecord,
    ) -> WorkEvidenceRecord:
        """为指定任务挂载一条客观履约证据。"""
        ...

    async def list_evidence(
        self,
        work_item_id: str,
        *,
        limit: int = 10,
    ) -> list[WorkEvidenceRecord]:
        """按时间倒序查询指定任务已挂载的所有履约证据。"""
        ...

    async def list_active_work_items(
        self,
        *,
        tenant_key: str | None = None,
        session_key: str | None = None,
        limit: int = 5,
    ) -> list[WorkItemRecord]:
        """查询所有处于活动中(未完结、非终态)的任务列表,支持多租户与会话隔离。"""
        ...


class InMemoryWorkItemStore:
    """基于进程内内存字典的任务存储实现 (In-Memory Store)。

    【适用场景】:
    本地单元测试、开发联调环境、以及不需要跨进程共享的轻量单机 Agent。
    【并发控制】:
    内部挂载 `asyncio.Lock()`,所有增删改查均受锁保护,确保协程并发安全。
    """

    def __init__(self) -> None:
        # 内存数据结构分区:
        self._intents: dict[str, UserIntentRecord] = {}              # 意图表: {intent_id: UserIntentRecord}
        self._work_items: dict[str, WorkItemRecord] = {}             # 任务表: {work_item_id: WorkItemRecord}
        self._checklists: dict[str, ChecklistRecord] = {}            # 清单表: {work_item_id: ChecklistRecord}
        self._events: dict[str, list[ActionEventRecord]] = {}        # 事件流水: {work_item_id: [ActionEventRecord, ...]}
        self._evidence: dict[str, list[WorkEvidenceRecord]] = {}     # 证据表: {work_item_id: [WorkEvidenceRecord, ...]}
        self._lock = asyncio.Lock()                                  # 协程异步锁

    async def create_user_intent(self, intent: UserIntentRecord) -> UserIntentRecord:
        """保存用户意图记录。"""
        async with self._lock:
            self._intents[intent.intent_id] = intent
            return intent

    async def create_work_item(self, work_item: WorkItemRecord) -> WorkItemRecord:
        """创建任务主记录。

        【设计亮点】:
        在创建任务的同时,会自动为该任务预先初始化一个空的 ChecklistRecord,
        保证后续大模型调用 `get_checklist` 时不用担心空指针异常。
        """
        async with self._lock:
            self._work_items[work_item.work_item_id] = work_item
            self._checklists.setdefault(
                work_item.work_item_id,
                ChecklistRecord(work_item_id=work_item.work_item_id),
            )
            return work_item

    async def get_work_item(self, work_item_id: str) -> WorkItemRecord | None:
        """根据任务 ID 查询主记录(自动清洗入参 ID 字符串两端的空白)。"""
        async with self._lock:
            return self._work_items.get(_clean_id(work_item_id))

    async def update_work_item(
        self,
        work_item_id: str,
        *,
        status: WorkItemStatus | None = None,
        current_summary: str | None = None,
        acceptance_criteria: list[str] | None = None,
        risk_level: WorkItemRiskLevel | None = None,
        priority: int | None = None,
    ) -> WorkItemRecord | None:
        """更新任务字段。

        【不可变对象模式 (dataclasses.replace)】:
        不直接在旧对象上进行侵入式修改,而是调用 `replace` 返回一个全新的不可变对象实例。
        这种模式广泛应用于金融系统与不可变数据架构,能有效防止多线程引用下的脏读与竞态条件。
        """
        async with self._lock:
            current = self._work_items.get(_clean_id(work_item_id))
            if current is None:
                return None

            # 自动维护终态时间戳 completed_at_ms
            completed_at = current.completed_at_ms
            if status in {"completed", "failed", "cancelled"} and completed_at is None:
                completed_at = now_ms()
            # 若任务从终态被重启(例如重新打开为 in_progress),清空完成时间戳
            if status not in {"completed", "failed", "cancelled"}:
                completed_at = None

            updated = replace(
                current,
                status=status or current.status,
                current_summary=(
                    current_summary
                    if current_summary is not None
                    else current.current_summary
                ),
                acceptance_criteria=(
                    list(acceptance_criteria)
                    if acceptance_criteria is not None
                    else current.acceptance_criteria
                ),
                risk_level=risk_level or current.risk_level,
                priority=priority if priority is not None else current.priority,
                updated_at_ms=now_ms(),
                completed_at_ms=completed_at,
            )
            self._work_items[updated.work_item_id] = updated
            return updated

    async def update_checklist(
        self,
        work_item_id: str,
        items: list[ChecklistItem],
    ) -> ChecklistRecord | None:
        """更新步骤清单。

        【业务自愈特性】:
        若当前任务状态还是 `open`(未正式开始),大模型更新了步骤清单即视为已经开始推进,
        系统会自动将任务状态推进为 `in_progress`,省去模型多余的一步调用。
        """
        async with self._lock:
            work_item_id = _clean_id(work_item_id)
            if work_item_id not in self._work_items:
                return None
            current = self._checklists.get(work_item_id)
            checklist = ChecklistRecord(
                work_item_id=work_item_id,
                items=items,
                checklist_id=(
                    current.checklist_id
                    if current is not None
                    else ChecklistRecord(work_item_id=work_item_id).checklist_id
                ),
                updated_at_ms=now_ms(),
            )
            self._checklists[work_item_id] = checklist
            # 联动更新主任务状态
            self._work_items[work_item_id] = replace(
                self._work_items[work_item_id],
                status=_next_status_for_checklist(self._work_items[work_item_id].status),
                updated_at_ms=now_ms(),
            )
            return checklist

    async def get_checklist(self, work_item_id: str) -> ChecklistRecord | None:
        """查询任务当前的 Checklist 清单。"""
        async with self._lock:
            return self._checklists.get(_clean_id(work_item_id))

    async def record_action_event(self, event: ActionEventRecord) -> ActionEventRecord:
        """记录任务审计动作流水。"""
        async with self._lock:
            self._events.setdefault(event.work_item_id, []).append(event)
            return event

    async def list_action_events(
        self,
        work_item_id: str,
        *,
        limit: int = 10,
    ) -> list[ActionEventRecord]:
        """获取任务动作审计事件(按创建时间倒序排列,最新事件排在最前)。"""
        async with self._lock:
            events = list(self._events.get(_clean_id(work_item_id), []))
        events.sort(key=lambda event: event.created_at_ms, reverse=True)
        return events[: max(1, int(limit or 10))]

    async def attach_evidence(self, evidence: WorkEvidenceRecord) -> WorkEvidenceRecord:
        """挂载客观业务证据。"""
        async with self._lock:
            self._evidence.setdefault(evidence.work_item_id, []).append(evidence)
            return evidence

    async def list_evidence(
        self,
        work_item_id: str,
        *,
        limit: int = 10,
    ) -> list[WorkEvidenceRecord]:
        """获取任务关联的客观证据(按创建时间倒序排列)。"""
        async with self._lock:
            evidence = list(self._evidence.get(_clean_id(work_item_id), []))
        evidence.sort(key=lambda item: item.created_at_ms, reverse=True)
        return evidence[: max(1, int(limit or 10))]

    async def list_active_work_items(
        self,
        *,
        tenant_key: str | None = None,
        session_key: str | None = None,
        limit: int = 5,
    ) -> list[WorkItemRecord]:
        """拉取当前活动中的有效任务。

        【过滤与排序算法】:
        1. 过滤掉所有已终结(completed/failed/cancelled)的任务;
        2. 按租户键(tenant_key)隔离,防止跨租户数据泄露;
        3. 按会话键(session_key)隔离,防止跨会话串任务;
        4. 双字段综合排序: 优先级优先(数值越小越靠前),同优先级下按最后更新时间倒序(最近活跃的靠前)。
        """
        async with self._lock:
            items = list(self._work_items.values())

        # 过滤未终结任务
        items = [
            item for item in items
            if item.status not in {"completed", "failed", "cancelled"}
        ]
        # 多租户隔离过滤
        if tenant_key is not None:
            items = [item for item in items if item.tenant_key == tenant_key]
        # 会话隔离过滤
        if session_key is not None:
            items = [item for item in items if item.session_key == session_key]

        # 排序：priority 升序（高优先在前），updated_at_ms 降序（最新更新在前）
        items.sort(key=lambda item: (item.priority, -item.updated_at_ms))
        return items[: max(1, int(limit or 5))]


# ==============================================================================
# 模块内部工具函数 (Helper Functions)
# ==============================================================================

def _clean_id(value: str) -> str:
    """清理并去除主键 ID 前后的空白字符。"""
    return str(value or "").strip()


def _next_status_for_checklist(status: WorkItemStatus) -> WorkItemStatus:
    """根据 Checklist 更新推导主任务的新状态。若是 open 则推导为 in_progress。"""
    if status == "open":
        return "in_progress"
    return status


def checklist_items_from_payload(raw_items: Any) -> list[ChecklistItem]:
    """将大模型工具入参中松散的 JSON 数据强健地解析为 ChecklistItem 强类型对象列表。

    【容错与自愈能力 (Defensive Parsing)】:
    大模型调用工具传参时经常格式多变:
    - 格式 1: 纯文本字符串列表 `["第一步", "第二步"]`
    - 格式 2: 完整字典列表 `[{"text": "步骤A", "status": "done", "note": "完成"}]`
    - 格式 3: 缺失字段或夹带非法类型
    本函数能自动兼容以上所有格式,过滤无效项,赋默认值,绝不崩溃!
    """
    if not isinstance(raw_items, list):
        return []
    items: list[ChecklistItem] = []
    for raw in raw_items:
        # 兼容纯字符串简化传参
        if isinstance(raw, str):
            text = raw.strip()
            if text:
                items.append(ChecklistItem(text=text))
            continue
        # 兼容字典结构传参
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        items.append(
            ChecklistItem(
                text=text,
                status=_checklist_status(raw.get("status")),
                note=_optional_str(raw.get("note")),
                item_id=_optional_str(raw.get("item_id")) or make_id("check"),
            )
        )
    return items


def _checklist_status(value: Any) -> ChecklistItemStatus:
    """对状态字符串做防呆校验,不在合法枚举内的自动兜底为 "pending"。"""
    text = str(value or "").strip().lower()
    if text in {"pending", "in_progress", "done", "skipped", "blocked"}:
        return text  # type: ignore[return-value]
    return "pending"


def _optional_str(value: Any) -> str | None:
    """将任意值清洗为非空字符串或 None。"""
    text = str(value or "").strip()
    return text or None
