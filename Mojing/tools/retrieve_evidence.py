"""面向主 Agent 的统一循证检索(Evidence Retrieval)入口工具。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Annotated, Any, Literal

from loguru import logger
from pydantic import BaseModel, Field

from Mojing.context.types import MediaRef
from Mojing.evidence import (
    EvidenceRoute,
    HistoricalImageRetriever,
    RecentAnalysisImageRetriever,
    TextMemoryRetriever,
    route_evidence_query,
)
from Mojing.tools.base import InjectedToolArg, Tool, ToolResult

if TYPE_CHECKING:
    from Mojing.llm.base import LLMProvider
    from Mojing.storage.image_repo import ImageRepository
    from Mojing.storage.memory_repo import AgentMemory


class RetrieveEvidenceArgs(BaseModel):
    route: Literal[
        "auto",
        "text_memory",
        "personal_docs",
        "personal_all",
        "historical_image",
        "recent_analysis_image",
    ] = Field(
        default="auto",
        description=(
            "证据类型。默认 auto；"
            "personal_docs 用于检索用户上传的个人病历/体检报告/医美记录及表格；"
            "personal_all 用于同时联合检索个人历史记忆与个人文档。"
        ),
    )
    query: str = Field(
        default="",
        description=(
            "可选的检索改写词（Agentic Query Rewrite）。"
            "当用户问题存在口语指代（如'上次刺痛的精华'）或需查具体化验指标时，填入更精准的检索词。"
        ),
    )
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")
    session_key: Annotated[str, InjectedToolArg] = Field(default="")
    origin_session_key: Annotated[str, InjectedToolArg] = Field(default="")
    user_query: Annotated[str, InjectedToolArg] = Field(default="")
    media: Annotated[list[str], InjectedToolArg] = Field(default_factory=list)
    message_id: Annotated[str | None, InjectedToolArg] = Field(default=None)


class RetrieveEvidenceTool(Tool):
    """针对用户当前问题检索恰当的个性化证据或历史记录。

    此工具为大模型可见的唯一证据检索统一入口；内部依据 ''EvidenceRouter'' 意图判定结果，
    按需委托给文本长期记忆、租户隔离的 ''PersonalRagStore''(个人上传文档与报告)或历史测肤图像检索器。
    """

    name = "retrieve_evidence"
    description = (
        "当用户的问题需要补充个人历史证据后再回答时调用。"
        "支持自动路由或显式指定："
        "text_memory（个人历史对话记忆）、personal_docs（个人上传的病历/体检报告PDF/医美Word及表格）、"
        "personal_all（同时检索个人记忆与个人文档）、"
        "historical_image（历史照片）、recent_analysis_image（刚上传的自拍）。"
        "若首次检索 confidence=low，可用改写后的 query 再次调用或向用户澄清，不要编造信息。"
        "不要用于泛泛护肤知识、普通闲聊，或当前上下文已经足够回答的情况。"
    )
    args_schema = RetrieveEvidenceArgs
    needs_followup = True
    execution_mode = "inline"
    tool_category = "sync_read"
    read_only = True
    cacheable = False
    business_ref_type = "evidence"
    business_ref_id_field = "job_id"

    def __init__(
        self,
        *,
        llm: LLMProvider,
        memory: AgentMemory,
        image_repo: ImageRepository,
    ) -> None:
        self._text_memory = TextMemoryRetriever(llm=llm, memory=memory)
        self._memory_db = getattr(memory, "_db", None)
        self._historical_image = HistoricalImageRetriever(image_repo=image_repo)
        self._recent_analysis_image = RecentAnalysisImageRetriever(
            image_repo=image_repo
        )

    async def execute(
        self,
        route: str = "auto",
        query: str = "",
        *,
        tenant_key: str = "",
        session_key: str = "",
        origin_session_key: str = "",
        user_query: str = "",
        media: list[str] | None = None,
        message_id: str | None = None,
        **_: Any,
    ) -> ToolResult:
        del session_key, origin_session_key, message_id
        eff_tenant = str(tenant_key or "").strip()
        eff_media = [
            str(ref).strip() for ref in (media or []) if str(ref or "").strip()
        ]
        effective_query = str(query or "").strip() or str(user_query or "").strip()
        explicit = str(route or "auto").strip()
        if explicit in {"personal_docs", "personal_all"}:
            return await self._retrieve_personal_rag(
                route_name=explicit,
                tenant_key=eff_tenant,
                query=effective_query,
                source_types=(
                    ["personal_doc"]
                    if explicit == "personal_docs"
                    else ["personal_memory", "personal_doc"]
                ),
            )

        resolved_route = self._resolve_route(
            route, effective_query=effective_query, has_media=bool(eff_media)
        )
        if resolved_route.kind == "text_memory":
            # 若开启显式 Query 改写或该租户已索引个人文档/报告，优先走严格租户隔离的 PersonalRagStore 混合检索
            if self._memory_db is not None and hasattr(self._memory_db, "acquire"):
                rag_res = await self._query_personal_rag(
                    tenant_key=eff_tenant,
                    query=effective_query,
                    source_types=["personal_memory", "personal_doc"],
                )
                if rag_res is not None and rag_res.hits:
                    return self._format_personal_rag_result(
                        route_name="text_memory",
                        reason=resolved_route.reason,
                        query=effective_query,
                        rag_res=rag_res,
                    )
            return await self._retrieve_text_memory(
                resolved_route, tenant_key=eff_tenant, query=effective_query
            )
        if resolved_route.kind == "historical_image":
            return await self._retrieve_historical_image(
                resolved_route, tenant_key=eff_tenant, media=eff_media
            )
        if resolved_route.kind == "recent_analysis_image":
            return await self._retrieve_recent_analysis_image(
                resolved_route, tenant_key=eff_tenant, media=eff_media
            )
        return _json_result(
            {
                "ok": True,
                "action": "no_evidence_needed",
                "route": "none",
                "reason": resolved_route.reason,
                "message_focus": (
                    "当前问题不需要额外召回历史证据。请基于当前上下文、用户画像和常识直接回答，"
                    "不要编造不存在的历史信息。"
                ),
            }
        )

    async def _query_personal_rag(
        self,
        *,
        tenant_key: str,
        query: str,
        source_types: list[str],
    ):
        if (
            self._memory_db is None
            or not hasattr(self._memory_db, "acquire")
            or not query
            or not tenant_key
        ):
            return None
        try:
            from Mojing.rag.personal_rag_store import PersonalRagStore

            store = PersonalRagStore(self._memory_db)
            return await store.search(
                tenant_key=tenant_key,
                query=query,
                source_types=source_types,
                top_k=4,
            )
        except Exception:
            return None

    def _format_personal_rag_result(
        self,
        *,
        route_name: str,
        reason: str,
        query: str,
        rag_res: Any,
    ) -> ToolResult:
        hits_payload = [
            {
                "doc_id": h.doc_id,
                "doc_name": h.doc_name,
                "source_type": h.source_type,
                "section_path": h.section_path,
                "chunk_type": h.chunk_type,
                "rrf_score": h.rrf_score,
                "vec_score": h.vec_score,
                "content": h.content,
            }
            for h in rag_res.hits
        ]
        confidence = str(getattr(rag_res, "confidence", "low"))
        focus = (
            "已检索到当前用户（租户硬隔离）的个人文档/记忆父级完整片段（含完整表格）。"
            "请严格依据返回指标与医嘱作答并标注来源文件名/章节。"
            if confidence in {"high", "medium"}
            else "当前检索置信度较低（confidence=low），请勿编造数据；请尝试换用更具体的关键词改写 query 再次调用 retrieve_evidence，或向用户核实。"
        )
        return _json_result(
            {
                "ok": True,
                "action": "evidence_retrieved" if hits_payload else "no_evidence_found",
                "route": route_name,
                "reason": reason,
                "query_used": query,
                "confidence": confidence,
                "top_vec_score": getattr(rag_res, "top_vec_score", 0.0),
                "hits": hits_payload,
                "message_focus": focus,
            }
        )

    async def _retrieve_personal_rag(
        self,
        *,
        route_name: str,
        tenant_key: str,
        query: str,
        source_types: list[str],
    ) -> ToolResult:
        rag_res = await self._query_personal_rag(
            tenant_key=tenant_key, query=query, source_types=source_types
        )
        if rag_res is not None and getattr(rag_res, "hits", None):
            return self._format_personal_rag_result(
                route_name=route_name,
                reason="tool_argument",
                query=query,
                rag_res=rag_res,
            )
        if route_name == "personal_all":
            fallback = await self._retrieve_text_memory(
                EvidenceRoute(kind="text_memory", reason="personal_all_fallback"),
                tenant_key=tenant_key,
                query=query,
            )
            try:
                parsed = json.loads(fallback.content)
                if (
                    parsed.get("content")
                    and parsed.get("content") != "（未找到相关历史记忆）"
                ):
                    return fallback
            except Exception as exc:
                logger.warning("retrieve_evidence personal_all fallback parse failed: {}", exc)
        if rag_res is None:
            return _json_result(
                {
                    "ok": True,
                    "action": "no_evidence_found",
                    "route": route_name,
                    "confidence": "low",
                    "hits": [],
                    "message_focus": "未检索到匹配的个人文档或记忆，请向用户确认或引导上传相关报告。",
                }
            )
        return self._format_personal_rag_result(
            route_name=route_name,
            reason="tool_argument",
            query=query,
            rag_res=rag_res,
        )

    def _resolve_route(
        self,
        route: str = "auto",
        *,
        effective_query: str = "",
        has_media: bool = False,
    ) -> EvidenceRoute:
        explicit = str(route or "auto").strip()
        if explicit in {"text_memory", "historical_image", "recent_analysis_image"}:
            return EvidenceRoute(kind=explicit, reason="tool_argument")
        return route_evidence_query(effective_query, has_current_media=has_media)

    async def _retrieve_text_memory(
        self,
        route: EvidenceRoute,
        *,
        tenant_key: str,
        query: str,
    ) -> ToolResult:
        content = (await self._text_memory.retrieve(query=query)).strip()
        if (
            (not content or content == "（未找到相关历史记忆）")
            and tenant_key
            and self._memory_db is not None
            and hasattr(self._memory_db, "acquire")
        ):
            try:
                async with self._memory_db.acquire() as conn:
                    row = await conn.fetchrow(
                        """
                        SELECT content_markdown
                        FROM agent.agent_documents
                        WHERE user_id = $1
                          AND document_name = 'USER.md'
                          AND deleted = false
                        LIMIT 1
                        """,
                        tenant_key,
                    )
                    if row and row["content_markdown"]:
                        content = f"【用户长期护肤档案与偏好 (USER.md)】\n{str(row['content_markdown']).strip()}"
            except Exception as exc:
                logger.warning("USER.md fallback lookup failed: {}", exc)
        return _json_result(
            {
                "ok": True,
                "action": "evidence_retrieved",
                "route": "text_memory",
                "reason": route.reason,
                "evidence_type": "memory",
                "content": content,
                "matched_history": list(route.matched_history),
                "matched_text_memory": list(route.matched_text_memory),
                "message_focus": (
                    "这是与用户当前问题相关的历史文字记忆证据。请先判断哪些内容能支撑当前问题，"
                    "再用自然口吻整理回答；不要逐字复述记忆正文。"
                    "如果内容为空或不相关，请诚实说明记不清，不要编造。"
                ),
            }
        )

    async def _retrieve_historical_image(
        self,
        route: EvidenceRoute,
        *,
        tenant_key: str,
        media: list[str],
    ) -> ToolResult:
        payload = await self._historical_image.retrieve(
            tenant_key=tenant_key, media=media
        )
        payload["route"] = "historical_image"
        payload["evidence_type"] = "image"
        payload["reason"] = route.reason
        payload["matched_history"] = list(route.matched_history)
        payload["matched_visual"] = list(route.matched_visual)
        return _json_result(
            payload,
            ok=bool(payload.get("ok", True)),
            media=_image_media_from_payload(
                payload, source="retrieve_evidence.historical_image"
            ),
        )

    async def _retrieve_recent_analysis_image(
        self,
        route: EvidenceRoute,
        *,
        tenant_key: str,
        media: list[str],
    ) -> ToolResult:
        payload = await self._recent_analysis_image.retrieve(
            tenant_key=tenant_key, media=media
        )
        payload["route"] = "recent_analysis_image"
        payload["evidence_type"] = "image"
        payload["reason"] = route.reason
        payload["matched_history"] = list(route.matched_history)
        payload["matched_visual"] = list(route.matched_visual)
        return _json_result(
            payload,
            ok=bool(payload.get("ok", True)),
            media=_image_media_from_payload(
                payload, source="retrieve_evidence.recent_analysis_image"
            ),
        )


def _json_result(
    payload: dict[str, Any],
    *,
    ok: bool = True,
    media: list[MediaRef] | None = None,
) -> ToolResult:
    return ToolResult(
        content=json.dumps(payload, ensure_ascii=False), ok=ok, media=list(media or [])
    )


def _image_media_from_payload(
    payload: dict[str, Any], *, source: str
) -> list[MediaRef]:
    if str(payload.get("action") or "").strip() != "image_fetched":
        return []

    image_url = str(payload.get("image_url") or "").strip()
    if not image_url:
        return []

    media_id = str(payload.get("image_id") or payload.get("job_id") or "").strip()
    detail_parts = []
    uploaded_at = str(payload.get("uploaded_at") or "").strip()
    image_status = str(
        payload.get("image_status") or payload.get("analysis_status") or ""
    ).strip()
    if uploaded_at:
        detail_parts.append(f"uploaded_at={uploaded_at}")
    if image_status:
        detail_parts.append(f"status={image_status}")

    return [
        MediaRef(
            type="image",
            url=image_url,
            media_id=media_id or None,
            source=source,
            detail=" ".join(detail_parts) or None,
        )
    ]
