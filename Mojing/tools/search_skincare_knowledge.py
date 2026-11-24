"""向主 Agent 暴露 SkinVault 成分药理与临床护肤知识库 RAG 检索能力的工具封装。"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from Mojing.rag.skinvault_retriever import (
    SkinVaultRetriever,
    format_skinvault_search_payload,
)
from Mojing.tools.base import Tool, ToolResult


class SearchSkincareKnowledgeArgs(BaseModel):
    query: str = Field(
        ..., description="要检索的护肤成分、配伍禁忌、妊娠安全或药理问题关键词。"
    )
    category: Literal[
        "all",
        "ingredient_pharmacology",
        "product_monograph",
        "clinical_guideline",
        "user_skin_history",
    ] = Field(
        default="all",
        description="知识库分类过滤；默认 all 检索全部相关权威切片。",
    )
    top_k: int = Field(
        default=3, ge=1, le=5, description="返回最相关的知识条目数量（1~5）。"
    )
    response_format: Literal["detailed", "concise"] = Field(
        default="detailed",
        description="返回格式：detailed 返回完整切片和元数据；concise 返回截断摘要以节省上下文。",
    )


class SearchSkincareKnowledgeTool(Tool):
    """面向 ''agent.skinvault_rag_chunks'' 成分药理库的只读混合检索工具。"""

    name = "search_skincare_knowledge"
    description = (
        "检索 SkinVault 权威护肤药理与临床红线知识库（成分作用机制、酸类/VC/蓝铜胜肽/烟酰胺配伍禁忌、"
        "妊娠期安全红线、屏障脂质比例等）。仅在用户询问具体成分机制、叠加禁忌、孕期安全性或单品药理时调用；"
        "普通问候、设备控灯或纯生活闲聊不要调用。多轮或长对话优先使用 response_format='concise'。"
    )
    args_schema = SearchSkincareKnowledgeArgs
    read_only = True

    def __init__(self, *, db: Any | None = None, mcp_hub: Any | None = None) -> None:
        self._mcp_hub = mcp_hub
        self._retriever = SkinVaultRetriever(db) if db is not None else None

    def concurrency_safe_for(self, params: dict[str, Any]) -> bool:
        return True

    async def execute(
        self,
        query: str,
        category: str = "all",
        top_k: int = 3,
        response_format: str = "detailed",
        **_: Any,
    ) -> ToolResult:
        if self._mcp_hub is not None:
            return await self._mcp_hub.call_tool(
                "mojing_skinvault_search",
                {
                    "query": query,
                    "category": category,
                    "top_k": top_k,
                    "response_format": response_format,
                },
            )
        if self._retriever is None:
            return ToolResult(
                ok=False,
                content=json.dumps(
                    {
                        "ok": False,
                        "error": "skinvault_db_unconfigured",
                        "next_step": "请检查 SkinVault 数据库连接或外部 MCP 配置。",
                    },
                    ensure_ascii=False,
                ),
            )
        cat = None if category == "all" else category
        chunks = await self._retriever.search(query=query, category=cat, top_k=top_k)
        payload = format_skinvault_search_payload(
            query,
            chunks,
            response_format=response_format,
        )
        return ToolResult(ok=True, content=json.dumps(payload, ensure_ascii=False))
