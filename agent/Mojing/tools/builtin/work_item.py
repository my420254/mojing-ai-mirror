"""
内置工作项治理工具套件 (WorkItem Governance Tools)

【架构背景与工程意义】
在复杂大模型自主体（Agent）开发中，最让工程师头疼的难题往往是：
1. 模型“开小差”或“忘记目标”：面对长达十几轮的多步骤复杂任务，模型在中途迷失方向或遗漏前置目标；
2. 假完成与盲目自信（Hallucinated Completion）：模型声称“我已经成功完成了代码部署/数据库备份”，但实际上压根没有成功执行真实工具；
3. 状态对齐黑盒：用户或前端看板无法实时感知任务推进到了第几步、当前遇到了什么卡点。

【治理四件套的核心闭环设计】
本模块基于业界标准的“目标管理与凭据对齐 (Goal-Driven & Evidence-Based Governance)”设计，提供了四大闭环工具：
1. `CreateWorkItemTool (create_work_item)`:
   - 目标锚定：将复杂大任务立项，明确业务目标 (goal)、验收标准 (acceptance_criteria) 与风险等级。
2. `UpdateChecklistTool (update_checklist)`:
   - 步骤编排与推进：维护动态待办清单 (Checklist)。支持初始批量创建步骤、按 item_id 局部更新执行状态 (in_progress / done / blocked)。
3. `AttachEvidenceTool (attach_evidence)`:
   - 交付凭据沉淀：在每一步关键动作后，将真实的物理产物（如生成的报表 ID、测试通过日志、任务信封 task_id）附着为不可篡改的证据。
4. `CompleteWorkItemTool (complete_work_item)`:
   - 硬防假完成闭环：在归档标记 completed 之前，底层强制校验是否存在有效凭据 (`list_evidence`)！若没有任何实操凭据，直接抛错驳回，彻底杜绝凭空臆想完成。
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from Mojing.tools.base import Tool, ToolResult
from Mojing.workitem.protocol import (
    ActionEventRecord,
    ChecklistItem,
    WorkEvidenceRecord,
    WorkItemRecord,
    now_ms,
)
from Mojing.workitem.store import WorkItemStore


class _WorkItemTool(Tool):
    """工作项工具抽象基类：封装通用状态与存储库引用"""

    # 工具类别：运行时治理工具
    tool_category = "runtime_governance"

    # 修改状态，非纯读
    read_only = False
    destructive = False

    # 状态写操作受锁或事务保护，标记非无锁并发
    concurrency_safe = False
    requires_approval = False
    risk_level = "medium"

    def __init__(self, store: WorkItemStore) -> None:
        """初始化基类

        Args:
            store: 底层工作项持久化存储库 (WorkItemStore)
        """
        self._store = store

    def _current_tenant_key(self) -> str | None:
        """获取当前绑定的租户隔离键 (tenant_key)"""
        return _optional_str(getattr(self, "_tenant_key", None))

    def _current_session_key(self) -> str | None:
        """获取当前绑定的会话隔离键 (session_key)"""
        return _optional_str(getattr(self, "_session_key", None))


class CreateWorkItemTool(_WorkItemTool):
    """创建工作项工具：为多步骤、长耗时、需交付凭据的复杂任务立项"""

    # 工具唯一标识
    name = "create_work_item"

    # 引导提示：限制大模型不要滥用此工具（普通闲聊、单步小动作不应立项，仅多步长任务立项）
    description = (
        "Create a trackable WorkItem for a multi-step, user-visible, "
        "cross-turn, side-effecting, or evidence-requiring task. Do not use "
        "for ordinary chat, simple explanations, tool discovery, or every "
        "small checklist step."
    )

    # 参数 JSON Schema
    parameters = {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "Short user-visible title for the work item.",
            },
            "goal": {
                "type": "string",
                "description": "What this work item should accomplish.",
            },
            "acceptance_criteria": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Concrete criteria that prove completion.",
            },
            "current_summary": {
                "type": "string",
                "description": "Initial progress summary.",
            },
            "risk_level": {
                "type": "string",
                "enum": ["low", "medium", "high"],
                "default": "low",
            },
            "priority": {
                "type": "integer",
                "description": "Lower number means higher priority.",
                "default": 100,
            },
        },
        "required": ["title", "goal"],
        "additionalProperties": False,
    }

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """参数强转与清洗：清理首尾空白，规范化验收标准列表与风险等级"""
        normalized = dict(params)
        normalized["title"] = str(normalized.get("title") or "").strip()
        normalized["goal"] = str(normalized.get("goal") or "").strip()
        normalized["acceptance_criteria"] = _string_list(
            normalized.get("acceptance_criteria")
        )
        normalized["current_summary"] = _optional_str(normalized.get("current_summary"))
        normalized["risk_level"] = _risk_level(normalized.get("risk_level"))
        try:
            normalized["priority"] = int(normalized.get("priority") or 100)
        except Exception:
            normalized["priority"] = 100
        return normalized

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        """必填校验：title 与 goal 必须非空"""
        errors: list[str] = []
        if not params.get("title"):
            errors.append("title is required")
        if not params.get("goal"):
            errors.append("goal is required")
        return errors

    async def execute(
        self,
        *,
        title: str,
        goal: str,
        acceptance_criteria: list[str] | None = None,
        current_summary: str | None = None,
        risk_level: str = "low",
        priority: int = 100,
    ) -> ToolResult:
        """异步执行工作项创建

        流程：
        1. 实例化 WorkItemRecord 并自动绑定 tenant_key/session_key；
        2. 持久化存储至 store；
        3. 记录一条 ActionEventRecord("work_item_created") 审计事件；
        4. 返回包含 work_item_id 和完整详情的结构化响应。
        """
        work_item = WorkItemRecord(
            title=title,
            goal=goal,
            tenant_key=self._current_tenant_key(),
            session_key=self._current_session_key(),
            acceptance_criteria=list(acceptance_criteria or []),
            current_summary=current_summary,
            risk_level=_risk_level(risk_level),
            priority=priority,
        )
        created = await self._store.create_work_item(work_item)

        # 记录创建审计事件
        event = ActionEventRecord(
            work_item_id=created.work_item_id,
            event_type="work_item_created",
            source="tool",
            tool_name=self.name,
            summary=f"Created WorkItem: {created.title}",
            payload={"goal": created.goal},
        )
        await self._store.record_action_event(event)

        return _json_result(
            {
                "ok": True,
                "action": "work_item_created",
                "work_item": created.to_dict(),
            }
        )


class UpdateChecklistTool(_WorkItemTool):
    """更新待办清单工具：为已有工作项创建步骤或局部修补执行状态"""

    # 工具唯一标识
    name = "update_checklist"

    # 明确指导：首次立项时传纯文本项创建，后续推荐通过 item_id 局部修补状态，切忌每次全量重写
    description = (
        "Create or patch the current local checklist for an existing WorkItem. "
        "Use text-only items to create initial todos. For existing todos, prefer "
        "updating a single item by item_id with status and optional note instead "
        "of rewriting the entire checklist."
    )

    # 参数 JSON Schema
    parameters = {
        "type": "object",
        "properties": {
            "work_item_id": {"type": "string"},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "item_id": {"type": "string"},
                        "text": {"type": "string"},
                        "status": {
                            "type": "string",
                            "enum": [
                                "pending",
                                "in_progress",
                                "done",
                                "skipped",
                                "blocked",
                            ],
                        },
                        "note": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
            },
        },
        "required": ["work_item_id", "items"],
        "additionalProperties": False,
    }

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """规范化待办清单补丁列表"""
        normalized = dict(params)
        normalized["work_item_id"] = str(normalized.get("work_item_id") or "").strip()
        normalized["items"] = _checklist_item_patches_from_payload(
            normalized.get("items")
        )
        return normalized

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        """业务规则校验：必须有 work_item_id、至少一个待办项、每一项必须具备 item_id 或 text"""
        errors: list[str] = []
        if not params.get("work_item_id"):
            errors.append("work_item_id is required")
        if not params.get("items"):
            errors.append("items must contain at least one checklist item")
        for index, item in enumerate(params.get("items") or [], start=1):
            if not item.get("item_id") and not item.get("text"):
                errors.append(
                    f"items[{index}] must include item_id for patching or text for creating"
                )
        return errors

    async def execute(self, *, work_item_id: str, items: list) -> ToolResult:
        """执行待办清单状态合流与更新

        流程：
        1. 验证目标工作项是否存在；
        2. 获取现有清单项，并核验传入的 item_id 是否合法；
        3. 增量合流 (_merge_checklist_items)：存在 item_id 则局部打补丁更新状态/笔记，无 item_id 则追加新项；
        4. 持久化落盘并记录 checklist_updated 审计事件。
        """
        # 1. 存在性检查
        if await self._store.get_work_item(work_item_id) is None:
            return ToolResult(
                content=f"Error: unknown work_item_id: {work_item_id}", ok=False
            )

        # 2. 校验传入的待修改 ID 是否真实存在于现有清单中
        current = await self._store.get_checklist(work_item_id)
        current_ids = {
            item.item_id
            for item in (current.items if current is not None else [])
            if item.item_id
        }
        for item in items:
            item_id = _optional_str(item.get("item_id"))
            if (
                item_id
                and item_id not in current_ids
                and not _optional_str(item.get("text"))
            ):
                return ToolResult(
                    content=(
                        f"Error: unknown checklist item_id: {item_id}. "
                        "Use an existing item_id or provide text to create a new checklist item."
                    ),
                    ok=False,
                )

        # 3. 增量合并现有项与补丁项
        merged_items = _merge_checklist_items(
            list(current.items) if current is not None else [],
            items,
        )
        if not merged_items:
            return ToolResult(
                content="Error: checklist update produced no items", ok=False
            )

        # 4. 落盘更新
        checklist = await self._store.update_checklist(work_item_id, merged_items)
        if checklist is None:
            return ToolResult(
                content=f"Error: unknown work_item_id: {work_item_id}", ok=False
            )

        # 5. 记录审计事件
        event = ActionEventRecord(
            work_item_id=work_item_id,
            event_type="checklist_updated",
            source="tool",
            tool_name=self.name,
            summary=f"Updated checklist with {len(checklist.items)} items",
        )
        await self._store.record_action_event(event)

        return _json_result(
            {
                "ok": True,
                "action": "checklist_updated",
                "checklist": checklist.to_dict(),
            }
        )


class AttachEvidenceTool(_WorkItemTool):
    """附加证据工具：为工作项绑定阶段性推进凭据或最终完成物"""

    # 工具唯一标识
    name = "attach_evidence"

    # 引导说明：强调证据必须是真实业务产物（如报表、任务ID、执行输出）
    description = (
        "Attach completion or progress evidence to a WorkItem. Evidence should "
        "refer to a real result, business object, runtime task, or inspected output."
    )

    # 参数 JSON Schema
    parameters = {
        "type": "object",
        "properties": {
            "work_item_id": {"type": "string"},
            "evidence_type": {"type": "string"},
            "summary": {"type": "string"},
            "business_ref_type": {"type": "string"},
            "business_ref_id": {"type": "string"},
            "runtime_task_id": {"type": "string"},
            "payload": {"type": "object"},
        },
        "required": ["work_item_id", "evidence_type", "summary"],
        "additionalProperties": False,
    }

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """清洗文本字段并确保 payload 为标准字典"""
        normalized = dict(params)
        for key in (
            "work_item_id",
            "evidence_type",
            "summary",
            "business_ref_type",
            "business_ref_id",
            "runtime_task_id",
        ):
            normalized[key] = _optional_str(normalized.get(key))
        payload = normalized.get("payload")
        normalized["payload"] = payload if isinstance(payload, dict) else None
        return normalized

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        """必填项校验：work_item_id, evidence_type, summary 均不可为空"""
        return [
            f"{key} is required"
            for key in ("work_item_id", "evidence_type", "summary")
            if not params.get(key)
        ]

    async def execute(
        self,
        *,
        work_item_id: str,
        evidence_type: str,
        summary: str,
        business_ref_type: str | None = None,
        business_ref_id: str | None = None,
        runtime_task_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> ToolResult:
        """异步附加证据记录并生成审计事件"""
        if await self._store.get_work_item(work_item_id) is None:
            return ToolResult(
                content=f"Error: unknown work_item_id: {work_item_id}", ok=False
            )

        # 构造持久化证据记录
        evidence = WorkEvidenceRecord(
            work_item_id=work_item_id,
            evidence_type=evidence_type,
            summary=summary,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            runtime_task_id=runtime_task_id,
            payload=payload,
        )
        attached = await self._store.attach_evidence(evidence)

        # 记录证据附加审计事件
        event = ActionEventRecord(
            work_item_id=work_item_id,
            event_type="evidence_attached",
            source="tool",
            tool_name=self.name,
            runtime_task_id=runtime_task_id,
            summary=f"Attached evidence: {evidence_type}",
            payload={"evidence_id": attached.evidence_id},
        )
        await self._store.record_action_event(event)

        return _json_result(
            {
                "ok": True,
                "action": "evidence_attached",
                "evidence": attached.to_dict(),
            }
        )


class CompleteWorkItemTool(_WorkItemTool):
    """完成工作项工具：在具备充分物化凭据的前提下，将工作项正式归档"""

    # 工具唯一标识
    name = "complete_work_item"

    # 引导说明：严禁仅凭模型主观“自我感觉完成”就调用本工具，必须具备真实凭据
    description = (
        "Mark a WorkItem as completed after enough evidence exists. Do not use "
        "this only because the model believes the task is done."
    )

    # 参数 JSON Schema
    parameters = {
        "type": "object",
        "properties": {
            "work_item_id": {"type": "string"},
            "summary": {"type": "string"},
        },
        "required": ["work_item_id", "summary"],
        "additionalProperties": False,
    }

    def cast_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """清洗参数"""
        normalized = dict(params)
        normalized["work_item_id"] = str(normalized.get("work_item_id") or "").strip()
        normalized["summary"] = str(normalized.get("summary") or "").strip()
        return normalized

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        """必填项校验"""
        return [
            f"{key} is required"
            for key in ("work_item_id", "summary")
            if not params.get(key)
        ]

    async def execute(self, *, work_item_id: str, summary: str) -> ToolResult:
        """异步执行工作项归档完成

        【关键防御逻辑】
        在将状态置为 completed 之前，必须调用 `list_evidence(work_item_id, limit=1)` 进行物理校验！
        如果没有任何一条通过 `attach_evidence` 绑定的真实业务凭据，直接报错驳回！
        """
        # 1. 存在性检查
        if await self._store.get_work_item(work_item_id) is None:
            return ToolResult(
                content=f"Error: unknown work_item_id: {work_item_id}", ok=False
            )

        # 2. 核心硬卡点：物理凭据检查（防幻觉完成）
        evidence = await self._store.list_evidence(work_item_id, limit=1)
        if not evidence:
            return ToolResult(
                content=(
                    "Error: cannot complete WorkItem without evidence. "
                    "Attach evidence first."
                ),
                ok=False,
            )

        # 3. 状态翻转为 completed 并更新最终总结
        updated = await self._store.update_work_item(
            work_item_id,
            status="completed",
            current_summary=summary,
        )
        if updated is None:
            return ToolResult(
                content=f"Error: unknown work_item_id: {work_item_id}", ok=False
            )

        # 4. 记录完成审计事件
        event = ActionEventRecord(
            work_item_id=work_item_id,
            event_type="work_item_completed",
            source="tool",
            tool_name=self.name,
            summary=summary,
        )
        await self._store.record_action_event(event)

        return _json_result(
            {
                "ok": True,
                "action": "work_item_completed",
                "work_item": updated.to_dict(),
            }
        )


def _json_result(payload: dict[str, Any]) -> ToolResult:
    """快捷构造不转义中文的 JSON ToolResult"""
    return ToolResult(content=json.dumps(payload, ensure_ascii=False))


def _string_list(value: Any) -> list[str]:
    """将任意输入清洗为非空字符串列表"""
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text:
            result.append(text)
    return result


def _checklist_item_patches_from_payload(raw_items: Any) -> list[dict[str, Any]]:
    """将来自模型调用的宽松 JSON 数据归一化为标准的待办项补丁列表

    支持两种输入形式：
    1. 纯文本字符串列表（如 ["第一步", "第二步"]）-> 自动转为新项创建补丁 `{"text": ...}`
    2. 结构化字典列表（含 item_id / status / note / text）-> 提取有效字段构造局部修改补丁
    """
    if not isinstance(raw_items, list):
        return []
    items: list[dict[str, Any]] = []
    for raw in raw_items:
        # 兼容纯字符串输入
        if isinstance(raw, str):
            text = raw.strip()
            if text:
                items.append({"text": text})
            continue
        if not isinstance(raw, dict):
            continue
        patch: dict[str, Any] = {}
        item_id = _optional_str(raw.get("item_id"))
        text = _optional_str(raw.get("text"))
        status = _checklist_status_or_none(raw.get("status"))
        if item_id:
            patch["item_id"] = item_id
        if text:
            patch["text"] = text
        if status is not None:
            patch["status"] = status
        if "note" in raw:
            patch["note"] = _optional_str(raw.get("note"))
        if patch:
            items.append(patch)
    return items


def _merge_checklist_items(
    existing_items: list[ChecklistItem],
    patches: list[dict[str, Any]],
) -> list[ChecklistItem]:
    """将待办补丁列表安全合流进现有待办项列表 (Checklist Merge Algorithm)

    规则：
    - 若补丁中携带 item_id 且存在于现有列表中：执行原地更新 (replace)，刷新更新时间戳；
    - 若补丁中仅携带 text 或新 item_id：作为全新项追加至列表尾部。
    """
    merged = list(existing_items)
    index_by_id = {
        item.item_id: index for index, item in enumerate(merged) if item.item_id
    }
    for patch in patches:
        item_id = _optional_str(patch.get("item_id"))
        # 1. 命中已有项：局部打补丁更新
        if item_id and item_id in index_by_id:
            index = index_by_id[item_id]
            current = merged[index]
            merged[index] = replace(
                current,
                text=_optional_str(patch.get("text")) or current.text,
                status=patch.get("status") or current.status,
                note=patch["note"] if "note" in patch else current.note,
                updated_at_ms=now_ms(),
            )
            continue

        # 2. 未指定已有 ID，但有 text：作为新项追加
        text = _optional_str(patch.get("text"))
        if not text:
            continue
        item_kwargs = {
            "text": text,
            "status": patch.get("status") or "pending",
            "note": patch.get("note"),
        }
        if item_id:
            item_kwargs["item_id"] = item_id
        item = ChecklistItem(**item_kwargs)
        index_by_id[item.item_id] = len(merged)
        merged.append(item)
    return merged


def _checklist_status_or_none(value: Any) -> str | None:
    """合法待办状态枚举过滤 (pending, in_progress, done, skipped, blocked)"""
    text = str(value or "").strip().lower()
    if text in {"pending", "in_progress", "done", "skipped", "blocked"}:
        return text
    return None


def _risk_level(value: Any) -> str:
    """合法风险等级枚举过滤 (low, medium, high，默认 low)"""
    text = str(value or "").strip().lower()
    if text in {"low", "medium", "high"}:
        return text
    return "low"


def _optional_str(value: Any) -> str | None:
    """安全转换为非空字符串或 None"""
    text = str(value or "").strip()
    return text or None
