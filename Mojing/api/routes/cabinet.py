"""面向 Mojing Backend 的内部多模态(VLM)护肤品包装识别接口。"""

from __future__ import annotations

import json
import os
import re
from typing import Any
from uuid import uuid4

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from loguru import logger
from pydantic import BaseModel, Field

from Mojing.config import make_llm_config
from Mojing.llm.messages import UserMessage, SystemMessage
from Mojing.llm.volcengine_chat_model import VolcengineChatModel, VolcengineConfig

router = APIRouter()


class _RiskIngredient(BaseModel):
    name: str = ""
    desc: str = ""


class _CabinetRecognizeResult(BaseModel):
    """业务上下文与交互状态传递载体，继承自 BaseModel。

    数据规范: 统一跨层通信数据结构，明确字段边界与默认值，便于序列化与全链路排查追踪。
    """
    is_skincare_product: bool = Field(
        default=False, description="图片中是否为可辨识的护肤品/化妆品包装"
    )
    brand: str = Field(default="", description="识别到的品牌中文名或英文名")
    product_name: str = Field(default="", description="识别到的具体产品名称")
    spec: str = Field(default="", description="识别到的净含量/规格，如 50ml、150g")
    category: str = Field(
        default="其他",
        description="产品分类：洁面/卸妆/爽肤水/化妆水/精华/眼霜/面霜/乳液/防晒/面膜/身体护理/其他",
    )
    efficacy_tags: list[str] = Field(
        default_factory=list, description="核心功效标签（2-4个）"
    )
    core_ingredients: list[str] = Field(
        default_factory=list, description="核心成分列表（2-5个）"
    )
    risk_ingredients: list[_RiskIngredient] = Field(
        default_factory=list, description="需要注意的刺激性或致痘风险成分"
    )
    reason: str = Field(default="", description="若未识别出护肤品，说明原因")


class _RecognizeRequest(BaseModel):
    user_id: str = ""
    image_base64: str = ""
    mime_type: str = "image/jpeg"


class _BarcodeLookupRequest(BaseModel):
    user_id: str = ""
    barcode: str = ""


_BARCODE_RE = re.compile(r"^[A-Za-z0-9_-]{6,32}$")
DEFAULT_BARCODE_LOOKUP_URL = "https://world.openbeautyfacts.org/api/v2/product/{barcode}.json"


def _make_cabinet_llm() -> VolcengineChatModel:
    cfg = make_llm_config()
    lite_model = (
        os.getenv("VOLCENGINE_HOOK_MODEL", "doubao-seed-2-0-lite-260428").strip()
        or cfg.model
    )
    lite_key = os.getenv("VOLCENGINE_HOOK_API_KEY", "").strip() or cfg.api_key
    return VolcengineChatModel(
        config=VolcengineConfig(
            model=lite_model,
            api_key=lite_key,
            api_base=cfg.api_base or "https://ark.cn-beijing.volces.com/api/v3",
            max_tokens=1024,
            temperature=0.1,
            thinking=False,
        )
    )


def _parse_cabinet_recognize_json(raw_text: str) -> _CabinetRecognizeResult:
    cleaned = str(raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").removeprefix("json").strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start : end + 1]
    return _CabinetRecognizeResult.model_validate_json(cleaned)


def _serialize_cabinet_draft(
    *,
    product_id: str,
    brand: str,
    product_name: str,
    spec: str,
    category: str,
    efficacy: list[str],
    ingredients: list[str],
    risks: list[dict[str, str]],
    commercial_img: str = "",
) -> dict[str, Any]:
    return {
        "id": product_id,
        "brand": brand,
        "productName": product_name,
        "spec": spec,
        "category": category,
        "usageStatus": "using",
        "identityStatus": "candidate",
        "inCabinet": False,
        "version": 1,
        "commercialImg": commercial_img,
        "efficacyTags": efficacy,
        "coreIngredients": ingredients,
        "riskIngredients": risks,
    }


@router.post("/internal/cabinet/recognize")
async def recognize_cabinet_product(
    body: _RecognizeRequest, request: Request
) -> JSONResponse:
    raw_b64 = str(body.image_base64 or "").strip()
    user_id = str(body.user_id or "").strip()
    mime = str(body.mime_type or "image/jpeg").strip() or "image/jpeg"
    if not raw_b64 or not user_id:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "msg": "user_id and image_base64 are required"},
        )

    data_url = (
        raw_b64 if raw_b64.startswith("data:") else f"data:{mime};base64,{raw_b64}"
    )
    vlm = _make_cabinet_llm()
    messages = [
        SystemMessage(
            content=(
                "你是专业护肤品包装视觉识别助手。请严格根据传入的图片内容识别护肤品品牌、产品全称、规格、分类与已知核心成分/功效。"
                "若图片模糊、遮挡或不是护肤品/化妆品包装，请将 is_skincare_product 设为 false 并在 reason 说明原因，绝不编造产品名。"
            )
        ),
        UserMessage(
            content=[
                {
                    "type": "text",
                    "text": (
                        "请识别图片中的护肤品，并严格只输出一个 JSON 对象，字段包括："
                        "is_skincare_product (bool), brand (str), product_name (str), spec (str), "
                        "category (str), efficacy_tags (list[str]), core_ingredients (list[str]), "
                        "risk_ingredients (list[{name, desc}]), reason (str)。"
                    ),
                },
                {"type": "image_url", "image_url": {"url": data_url}},
            ]
        ),
    ]
    try:
        ai_msg = await vlm.ainvoke(messages)
        res = _parse_cabinet_recognize_json(str(getattr(ai_msg, "content", "") or ""))
    except Exception as exc:
        logger.warning("cabinet VLM recognize failed: {}", exc)
        return JSONResponse(
            status_code=502,
            content={"ok": False, "msg": "识图模型调用失败，请重试或手动录入"},
        )

    if (
        not res.is_skincare_product
        or not res.brand.strip()
        or not res.product_name.strip()
    ):
        return JSONResponse(
            status_code=422,
            content={
                "ok": False,
                "msg": res.reason.strip()
                or "未识别到清晰的护肤品包装，请重拍或点击手动录入",
            },
        )

    product_id = f"prod_{uuid4().hex[:10]}"
    brand = res.brand.strip()
    product_name = res.product_name.strip()
    spec = res.spec.strip()
    category = res.category.strip() or "其他"
    efficacy = [x.strip() for x in res.efficacy_tags if str(x).strip()][:5]
    ingredients = [x.strip() for x in res.core_ingredients if str(x).strip()][:6]
    risks = [
        {"name": r.name.strip(), "desc": r.desc.strip()}
        for r in res.risk_ingredients
        if r.name.strip()
    ]

    container = getattr(request.app.state, "container", None)
    db = getattr(container, "db", None) if container is not None else None
    if db is not None:
        try:
            async with db.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO backend.skincare_cabinet_products (
                        product_id, user_id, brand, product_name, spec, category,
                        usage_status, usage_status_source, identity_status, in_cabinet,
                        efficacy_tags_json, core_ingredients_json, payload_json
                    )
                    VALUES (
                        $1, $2::uuid, $3, $4, $5, $6,
                        'using', 'ai_inferred', 'candidate', FALSE,
                        $7::jsonb, $8::jsonb, $9::jsonb
                    )
                    """,
                    product_id,
                    user_id,
                    brand,
                    product_name,
                    spec,
                    category,
                    json.dumps(efficacy, ensure_ascii=False),
                    json.dumps(ingredients, ensure_ascii=False),
                    json.dumps({"risk_ingredients": risks}, ensure_ascii=False),
                )
        except Exception as exc:
            logger.warning("cabinet recognize PG insert failed: {}", exc)
            return JSONResponse(
                status_code=500,
                content={"ok": False, "msg": "保存识别结果失败，请重试"},
            )

    return JSONResponse(
        status_code=200,
        content=_serialize_cabinet_draft(
            product_id=product_id,
            brand=brand,
            product_name=product_name,
            spec=spec,
            category=category,
            efficacy=efficacy,
            ingredients=ingredients,
            risks=risks,
        ),
    )


def _format_barcode_url(barcode: str) -> str:
    template = os.getenv("BARCODE_LOOKUP_API_URL", "").strip() or DEFAULT_BARCODE_LOOKUP_URL
    if "{barcode}" in template:
        return template.format(barcode=barcode)
    return f"{template.rstrip('/')}/{barcode}.json"


@router.post("/internal/cabinet/barcode")
async def lookup_cabinet_barcode(body: _BarcodeLookupRequest) -> JSONResponse:
    """根据条形码查询 Open Beauty Facts 开源数据库，并将返回元数据结构化为护肤品入柜草稿。"""
    barcode = str(body.barcode or "").strip()
    if not _BARCODE_RE.match(barcode):
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "found": False,
                "barcode": barcode,
                "msg": "条码格式无效，请输入 6-32 位数字或字母条码",
            },
        )

    lookup_url = _format_barcode_url(barcode)
    try:
        async with httpx.AsyncClient(timeout=8.0, trust_env=False) as client:
            resp = await client.get(
                lookup_url,
                params={
                    "fields": "product_name,product_name_zh,brands,quantity,categories,ingredients_text,ingredients_text_zh,image_front_small_url,image_front_url",
                },
                headers={"User-Agent": "MojingAgent/1.0 (+https://mojing.local)"},
            )
    except httpx.HTTPError as exc:
        logger.warning("barcode lookup request failed for {}: {}", barcode, exc)
        return JSONResponse(
            status_code=502,
            content={
                "ok": False,
                "found": False,
                "source": "openbeautyfacts",
                "barcode": barcode,
                "msg": "公开条码库暂时不可用，请重试或改用拍照/手动录入",
            },
        )

    if resp.status_code == 404:
        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "found": False,
                "source": "openbeautyfacts",
                "barcode": barcode,
                "msg": "未在公开条码库查到该商品，可改用「拍照识别包装」或手动填写",
            },
        )
    if resp.status_code >= 500:
        logger.warning(
            "barcode lookup upstream error for {}: status={}", barcode, resp.status_code
        )
        return JSONResponse(
            status_code=502,
            content={
                "ok": False,
                "found": False,
                "source": "openbeautyfacts",
                "barcode": barcode,
                "msg": "公开条码库返回服务异常，请稍后重试或改用拍照/手动录入",
            },
        )

    try:
        obf_json = resp.json()
    except Exception as exc:
        logger.warning("barcode lookup invalid json for {}: {}", barcode, exc)
        return JSONResponse(
            status_code=502,
            content={
                "ok": False,
                "found": False,
                "source": "openbeautyfacts",
                "barcode": barcode,
                "msg": "公开条码库响应解析失败，请稍后重试或手动录入",
            },
        )

    raw_product = obf_json.get("product") if isinstance(obf_json, dict) else None
    if not isinstance(raw_product, dict) or obf_json.get("status") != 1:
        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "found": False,
                "source": "openbeautyfacts",
                "barcode": barcode,
                "msg": "未在公开条码库查到该商品，可改用「拍照识别包装」或手动填写",
            },
        )

    raw_brand = str(raw_product.get("brands") or "").split(",")[0].strip()
    raw_name = str(
        raw_product.get("product_name_zh") or raw_product.get("product_name") or ""
    ).strip()
    raw_spec = str(raw_product.get("quantity") or "").strip()
    raw_categories = str(raw_product.get("categories") or "").strip()
    raw_ing_text = str(
        raw_product.get("ingredients_text_zh") or raw_product.get("ingredients_text") or ""
    ).strip()
    raw_image = str(
        raw_product.get("image_front_small_url") or raw_product.get("image_front_url") or ""
    ).strip()

    if not raw_name and not raw_brand:
        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "found": False,
                "source": "openbeautyfacts",
                "barcode": barcode,
                "msg": "公开条码库中该条码缺少商品名信息，可改用「拍照识别包装」或手动填写",
            },
        )

    obf_excerpt = {
        "barcode": barcode,
        "brands": raw_brand,
        "product_name": raw_name,
        "quantity": raw_spec,
        "categories": raw_categories,
        "ingredients_text": raw_ing_text[:1500],
    }

    brand = raw_brand
    product_name = raw_name
    spec = raw_spec
    category = "护肤品"
    efficacy: list[str] = []
    ingredients: list[str] = [
        item.strip() for item in re.split(r"[,，、;；]", raw_ing_text) if item.strip()
    ][:6]
    risks: list[dict[str, str]] = []

    try:
        llm = _make_cabinet_llm()
        messages = [
            SystemMessage(
                content=(
                    "你是护肤品数据整理与翻译助手。严格仅基于传入的 Open Beauty Facts 条码库原始字段，整理输出简体中文护肤品档案 JSON，绝不编造任何未出现的品牌或成分。"
                    "若原始分类/商品名明确是非护肤或非个人护理产品，设 is_skincare_product 为 false 并在 reason 说明。"
                )
            ),
            UserMessage(
                content=(
                    "请把下方条码库原始信息整理为严格合法的单层 JSON 对象："
                    "is_skincare_product (bool), brand (str), product_name (str), spec (str), "
                    "category (str，从 洁面/化妆水/精华/乳液/面霜/防晒/眼霜/面膜/护肤品 中选), "
                    "efficacy_tags (list[str], 至多5项), core_ingredients (list[str], 至多6项中文成分), "
                    "risk_ingredients (list[{name, desc}], 至多3项常见致敏或刺激风险成分说明), reason (str)。\n"
                    f"原始数据：{json.dumps(obf_excerpt, ensure_ascii=False)}"
                )
            ),
        ]
        ai_msg = await llm.ainvoke(messages)
        res = _parse_cabinet_recognize_json(str(getattr(ai_msg, "content", "") or ""))
        if not res.is_skincare_product:
            return JSONResponse(
                status_code=200,
                content={
                    "ok": True,
                    "found": False,
                    "source": "openbeautyfacts",
                    "barcode": barcode,
                    "msg": res.reason or "该条码对应商品非护肤品类，请确认后手动填写",
                },
            )
        brand = res.brand.strip() or raw_brand
        product_name = res.product_name.strip() or raw_name
        spec = res.spec.strip() or raw_spec
        category = res.category.strip() or "护肤品"
        efficacy = [x.strip() for x in res.efficacy_tags if x.strip()][:5]
        ingredients = [x.strip() for x in res.core_ingredients if x.strip()][:6] or ingredients
        risks = [
            {"name": r.name.strip(), "desc": r.desc.strip()}
            for r in res.risk_ingredients
            if r.name.strip()
        ][:3]
    except Exception as exc:
        logger.warning("barcode LLM normalization fallback for {}: {}", barcode, exc)
        if not product_name:
            return JSONResponse(
                status_code=502,
                content={
                    "ok": False,
                    "found": False,
                    "source": "openbeautyfacts",
                    "barcode": barcode,
                    "msg": "条码商品信息整理失败，请稍后重试或手动录入",
                },
            )

    return JSONResponse(
        status_code=200,
        content={
            "ok": True,
            "found": True,
            "source": "openbeautyfacts",
            "barcode": barcode,
            "product": _serialize_cabinet_draft(
                product_id="",
                brand=brand,
                product_name=product_name,
                spec=spec,
                category=category,
                efficacy=efficacy,
                ingredients=ingredients,
                risks=risks,
                commercial_img=raw_image,
            ),
        },
    )
