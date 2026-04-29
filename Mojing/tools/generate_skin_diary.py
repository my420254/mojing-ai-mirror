"""GenerateSkinDiaryTool — 确认最新肌肤日记数据已就绪。

此工具仅在肌肤日记子 Agent 内部使用，不暴露给主 Agent。

设计说明：
  - 最新分析结果由子 Agent 每轮通过 fetch_dynamic_sections() 动态注入。
  - 工具返回 has_data，模型据此判断是否需要继续解释或提示暂无结果。
"""

from __future__ import annotations

import json

from loguru import logger

from simpleclaw.tools.base import Tool, ToolResult
from Mojing.storage.skin_diary_result_repo import SkinDiaryResultRepository


class GenerateSkinDiaryTool(Tool):
    """Generate a structured skin diary from the latest synced skin profile.

    Use this only inside the skin_diary sub-agent when the user asks for a
    fresh diary analysis or when there is no analysis in the current context.
    """

    name = "generate_skin_diary"
    description = (
        "Generate a structured skin diary from the latest synced skin profile. "
        "Use this only inside the skin_diary sub-agent when the user asks for a "
        "fresh diary analysis."
    )
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
    }

    needs_followup = True  # 工具返回 has_data 确认，模型据此在第 2 轮组织回复

    def __init__(self, result_repo: SkinDiaryResultRepository) -> None:
        self._result_repo = result_repo
        self._tenant_key = "__default__"

    def set_context(
        self,
        *,
        tenant_key: str = "",
        **_,
    ) -> None:
        """由 SubagentStore 在每轮执行前注入租户上下文。"""
        if tenant_key:
            self._tenant_key = tenant_key

    async def execute(self, **_) -> ToolResult:
        """后台确认最新分析结果已就绪（返回值不注入模型，仅供日志追踪）。

        实际数据会在下一轮由 fetch_dynamic_sections() 动态注入，
        模型拿到 has_data 后即可决定如何组织回复。
        """
        result = await self._result_repo.get_latest(self._tenant_key)
        has_data = result is not None
        logger.info(
            "generate_skin_diary: tenant={} has_data={}",
            self._tenant_key, has_data,
        )
        return ToolResult(
            content=json.dumps(
                {
                    "ok": True,
                    "has_data": has_data,
                    "latest_diary_date": result.get("diary_date") if result else None,
                    "latest_diary_slot": result.get("diary_slot") if result else None,
                    "manual_regeneration_policy": (
                        "如果本轮是用户第一次要求再生成且已有历史日记，先展示历史；"
                        "只有用户明确不满意或继续要求刷新时，才生成新版本并保留旧版本。"
                    ),
                },
                ensure_ascii=False,
            )
        )
