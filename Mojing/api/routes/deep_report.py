"""基于 5 步 LangGraph 工作流的内部深度报告重新生成路由。"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import BaseModel

from Mojing.services._pg_helpers import is_uuid

router = APIRouter()

# 每个周期只允许 1 份初始成稿 + 1 次显式重新生成；继续重复点击必须在调用大模型前拦截。
_DAILY_REPORT_CAP = 2
_QUOTA_MSG = "今天的深度报告和一次重新生成都已经用过了。请打开已有报告。不要说已经开始生成新报告。"
_SELFIE_MSG = "请先拍一张清晰的正面自拍，再重新生成深度报告。不要说已经开始生成。"
_QUERY_MSG = (
    "深度报告查询失败。不要说还没有报告，也不要开始生成新报告，请让用户稍后再试。"
)
_PERSIST_MSG = "深度报告写入失败，不要说报告已经生成。"


class _RegenerateRequest(BaseModel):
    user_id: str = ""
    topic: str = "综合肤质与屏障修护"
    source_image_url: str = ""


async def _regenerate_guard(
    db: object, user_id: str, source_image_url: str
) -> tuple[str, JSONResponse | None]:
    """前置门禁：当配额不足、缺少测肤自拍或查询前提不满足时，在调用大模型前直接拦截重生成请求。"""
    if db is None:
        return source_image_url, None
    if not is_uuid(user_id):
        return source_image_url, JSONResponse(
            status_code=400, content={"ok": False, "msg": "user_id is required"}
        )
    try:
        async with db.acquire() as conn:  # type: ignore[attr-defined]
            count = await conn.fetchval(
                """
                SELECT COUNT(*) FROM backend.deep_reports
                WHERE user_id = $1::uuid AND deleted = FALSE
                  AND (created_at AT TIME ZONE 'Asia/Shanghai')::date
                      = (NOW() AT TIME ZONE 'Asia/Shanghai')::date
                """,
                user_id,
            )
            if not source_image_url:
                row = await conn.fetchrow(
                    """
                    SELECT image_url FROM backend.skin_analyses
                    WHERE user_id = $1::uuid AND deleted = FALSE AND image_url <> ''
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    user_id,
                )
                if row:
                    source_image_url = str(row["image_url"] or "").strip()
    except Exception as exc:
        logger.warning("deep_report regenerate precheck failed: {}", exc)
        return source_image_url, JSONResponse(
            status_code=500, content={"ok": False, "msg": _QUERY_MSG}
        )
    if int(count or 0) >= _DAILY_REPORT_CAP:
        return source_image_url, JSONResponse(
            status_code=429, content={"ok": False, "msg": _QUOTA_MSG}
        )
    if not source_image_url:
        return source_image_url, JSONResponse(
            status_code=400, content={"ok": False, "msg": _SELFIE_MSG}
        )
    return source_image_url, None


@router.post("/internal/deep-report/regenerate")
async def regenerate_deep_report(
    body: _RegenerateRequest, request: Request
) -> JSONResponse:
    del body, request
    return JSONResponse(
        status_code=410,
        content={
            "ok": False,
            "msg": "internal deep-report regenerate is retired; use external deep_research engine",
        },
    )
