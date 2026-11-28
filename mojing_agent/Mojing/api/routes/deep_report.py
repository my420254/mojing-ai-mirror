from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

router = APIRouter()


class _RegenerateRequest(BaseModel):
    user_id: str = ""
    topic: str = "综合肤质与屏障修护"
    source_image_url: str = ""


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
