"""DreamSubagent 专用的结构化记忆变更集写入工具。

本模块仅收口 Dream 夜间记忆反思子智能体实际使用的 ApplyMemoryChangeSetTool，
所有长期记忆的新增、更新、合并与删除都通过 MemoryChangeSetWriter 进行统一证据核验与受控落库。
"""

from __future__ import annotations

from typing import Any

from Mojing.subagent.dream.mutation import (
    DocumentUpdateWriter,
    MemoryChangeSetWriter,
    parse_memory_changeset,
)
from Mojing.subagent.dream.tools.common import json_result
from Mojing.tools.base import Tool, ToolResult


class ApplyDocumentUpdateTool(Tool):
    """Dream 睡眠对账专用的 USER.md / SKIN_NOTES.md 受控更新工具。"""

    name = "apply_document_update"
    description = (
        "Reconcile and update USER.md (one editable section: identity/style/skin/lifestyle/goals) "
        "or SKIN_NOTES.md (complete concise skin trend & product tolerance notes <= 800 chars). "
        "Requires concrete evidence_refs and reason; active safety redlines in USER.md#skin must be preserved."
    )
    parameters = {
        "type": "object",
        "properties": {
            "doc_name": {
                "type": "string",
                "enum": ["USER.md", "SKIN_NOTES.md"],
            },
            "section": {
                "type": "string",
                "enum": ["identity", "style", "skin", "lifestyle", "goals"],
                "description": "Required when doc_name is USER.md; omit for SKIN_NOTES.md.",
            },
            "content": {"type": "string"},
            "reason": {"type": "string"},
            "evidence_refs": {"type": "object"},
            "superseded_redlines": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Only set when user/report explicitly revoked a prior [来源: ...] redline.",
            },
        },
        "required": ["doc_name", "content", "reason", "evidence_refs"],
    }
    needs_followup = True
    execution_mode = "inline"
    read_only = False
    tool_category = "sync_write"
    risk_level = "medium"
    destructive = False
    concurrency_safe = False
    exposure_scope = "agent"

    def __init__(self, *, document_repo: Any, tenant_key: str) -> None:
        self._writer = DocumentUpdateWriter(document_repo)
        self._tenant_key = tenant_key
        self.last_result: dict[str, Any] | None = None

    async def execute(
        self,
        *,
        doc_name: str,
        content: str,
        reason: str,
        evidence_refs: dict[str, Any],
        section: str = "",
        superseded_redlines: list[str] | None = None,
    ) -> ToolResult:
        result = await self._writer.apply(
            tenant_key=self._tenant_key,
            doc_name=doc_name,
            content=content,
            reason=reason,
            evidence_refs=evidence_refs,
            section=section,
            superseded_redlines=superseded_redlines,
        )
        self.last_result = result
        return json_result(result, ok=bool(result.get("ok")))


class ApplyMemoryChangeSetTool(Tool):
    """Dream 夜间反思记忆变更集统一写入工具，强制校验每条操作的证据引用与变更原因。"""

    name = "apply_memory_changeset"
    description = (
        "Apply one structured Dream memory change set. Supports create, update, merge, delete, and noop. "
        "Every action must include evidence_refs and a concrete reason."
    )
    parameters = {
        "type": "object",
        "properties": {
            "actions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "action_id": {"type": "string"},
                        "operation": {
                            "type": "string",
                            "enum": ["create", "update", "merge", "delete", "noop"],
                        },
                        "target_topic": {"type": "string"},
                        "source": {"type": "string"},
                        "memory_type": {"type": "string", "enum": ["skin", "chitchat"]},
                        "description": {"type": "string"},
                        "content": {"type": "string"},
                        "merge_from_topics": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "evidence_refs": {"type": "object"},
                        "reason": {"type": "string"},
                        "confidence": {
                            "type": "string",
                            "enum": ["low", "medium", "high"],
                        },
                    },
                    "required": ["action_id", "operation", "reason", "evidence_refs"],
                },
            },
        },
        "required": ["actions"],
    }
    needs_followup = True
    execution_mode = "inline"
    read_only = False
    tool_category = "sync_write"
    risk_level = "medium"
    destructive = False
    concurrency_safe = False
    exposure_scope = "agent"

    def __init__(
        self, *, db: Any, tenant_key: str, full_mutation_allowed: bool
    ) -> None:
        """初始化记忆变更集写入工具。

        入参说明:
            db: 数据库连接池实例。
            tenant_key: 租户唯一标识，严格锁定只能操作当前租户记忆。
            full_mutation_allowed: 是否允许跨肤质维度的全量记忆变更。
        """
        self._writer = MemoryChangeSetWriter(db)
        self._tenant_key = tenant_key
        self._full_mutation_allowed = full_mutation_allowed
        self.last_result: dict[str, Any] | None = None

    async def execute(self, *, actions: list[dict[str, Any]]) -> ToolResult:
        """解析并受控执行一次结构化记忆变更集。

        入参说明:
            actions: 待执行的记忆变更动作列表。

        返回值:
            包含每条动作执行结果的结构化 ToolResult。
        """
        changeset = parse_memory_changeset({"actions": actions})
        result = await self._writer.apply(
            tenant_key=self._tenant_key,
            changeset=changeset,
            full_mutation_allowed=self._full_mutation_allowed,
        )
        self.last_result = result
        return json_result(result, ok=bool(result.get("ok")))
