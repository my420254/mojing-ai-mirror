"""主 Agent 显式长期记忆工具（remember）：经 MemoryKeeper 统一落盘并支持冲突覆盖与写防重放。"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from Mojing.memory.keeper import MemoryKeeper
from Mojing.tools.base import InjectedToolArg, Tool, ToolResult


class RememberArgs(BaseModel):
    """RememberTool 入参约束。"""

    topic: str = Field(
        description=(
            "简洁语义主题键，如 'allergen:alcohol'、'skincare_goal'、'skin_redline'。"
            "若更新已有记忆，保持同一 topic 即可自动保留旧版本历史并标记 outdated。"
        )
    )
    content: str = Field(
        description="明确需要跨会话长期记住的客观事实或用户偏好正文（如“用户对高浓度酒精过敏，忌用含变性乙醇产品”）。"
    )
    description: str = Field(
        default="",
        description="可选的一句话摘要标题（默认自动取 content 前 80 字）。",
    )
    memory_type: Literal["preference", "allergy", "skin", "goal", "routine_habit"] = Field(
        default="preference",
        description="记忆类别：allergy（过敏禁忌）/ skin（肤质事实）/ goal（护肤目标）/ routine_habit（作息习惯）/ preference（通用偏好）。",
    )
    importance: int = Field(
        default=4,
        ge=1,
        le=5,
        description="重要程度 1~5（过敏与红线建议 5，常规偏好 3~4）。",
    )
    supersedes_topic: str = Field(
        default="",
        description="可选：若本条新事实明确推翻了另一个旧主题键，填入旧 topic 使其标记为 outdated。",
    )
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")


class RememberTool(Tool):
    """把用户明确要求记住的长期偏好、过敏禁忌或目标变化通过 MemoryKeeper 写入 PostgreSQL。"""

    name = "remember"
    description = (
        "当用户明确表示“帮我记住…”、“以后记住…”，或交代需要跨会话长期保持的过敏原、护肤红线、"
        "偏好与事实变更时调用。更新同一 topic 或传入 supersedes_topic 会自动将旧事实标为 outdated 并关联 superseded_by。"
        "不要用于普通寒暄或护肤柜产品入柜操作。"
    )
    args_schema = RememberArgs
    needs_followup = True
    execution_mode = "inline"
    tool_category = "sync_write"
    read_only = False
    should_defer = True
    cacheable = False
    business_ref_type = "memory"

    def __init__(self, *, db: Any) -> None:
        self._db = db

    async def execute(
        self,
        *,
        topic: str,
        content: str,
        description: str = "",
        memory_type: str = "preference",
        importance: int = 4,
        supersedes_topic: str = "",
        tenant_key: str = "",
        **_: Any,
    ) -> ToolResult:
        """通过 MemoryKeeper 安全写入或更新长期记忆，具备同内容去重与写冲突留痕。"""
        clean_tenant = str(tenant_key or "").strip()
        if not clean_tenant:
            return ToolResult.fail("tenant_key_missing")
        if self._db is None:
            return ToolResult.fail("memory_database_unavailable")

        keeper = MemoryKeeper(self._db, tenant_key=clean_tenant, source="main")
        conflict_topics = (supersedes_topic,) if str(supersedes_topic or "").strip() else ()
        outcome = await keeper.store_fact(
            key=topic,
            content=content,
            description=description,
            memory_type=memory_type,
            importance=importance,
            conflict_topics=conflict_topics,
            writer="remember_tool",
        )
        if outcome.status == "rejected":
            return ToolResult.fail(
                outcome.reason or "remember_rejected",
                content=json.dumps(
                    {
                        "ok": False,
                        "action": "rejected",
                        "reason": outcome.reason,
                        "topic": outcome.key,
                    },
                    ensure_ascii=False,
                ),
            )
        if outcome.status == "unchanged":
            return ToolResult.success(
                json.dumps(
                    {
                        "ok": True,
                        "action": "unchanged",
                        "topic": outcome.key,
                        "message_focus": "这条记忆此前已经保存且内容一致，无需重复写入。",
                    },
                    ensure_ascii=False,
                )
            )
        return ToolResult.success(
            json.dumps(
                {
                    "ok": True,
                    "action": outcome.status,
                    "topic": outcome.key,
                    "superseded_topics": list(outcome.superseded_keys),
                    "message_focus": "已长期记住该偏好或事实，并已同步处理历史冲突版本。",
                },
                ensure_ascii=False,
            )
        )


__all__ = ["RememberArgs", "RememberTool"]
