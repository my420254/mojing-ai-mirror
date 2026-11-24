"""对外暴露实时天气查询与 SkinVault 成分药理检索工具的 FastMCP 服务端。

遵循 MCP 工具开发规范：
- 服务端与工具名均采用小写蛇形命名并带服务前缀(''mojing_external_sources_mcp''、
  ''mojing_weather_query''、''mojing_skinvault_search'')
- 严格的 Pydantic v2 入参校验模型(''str_strip_whitespace=True''、''extra="forbid"'')
- 准确声明 MCP ''ToolAnnotations''(''readOnlyHint''、''destructiveHint''、''idempotentHint''、''openWorldHint'')
- 支持无状态 Streamable HTTP ASGI 应用部署及命令行 ''--transport streamable-http|stdio''
- 严格 Fail-Closed 返回结构化 JSON 错误，绝不伪造天气或成分药理事实
"""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any, Literal

from fastmcp import FastMCP
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from Mojing.rag.skinvault_retriever import (
    SkinVaultRetriever,
    format_skinvault_search_payload,
)
from Mojing.services.weather import VolcengineWeatherSearchService


class WeatherQueryInput(BaseModel):
    """查询实时外部天气卡片的工具输入模型。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    location: str = Field(
        ...,
        min_length=1,
        max_length=120,
        description="City, district, or 'lat,lon' explicitly named or authorized for the user, e.g. '上海' or '北京海淀'.",
    )
    focus: Literal["general", "outing", "skincare"] = Field(
        default="general",
        description="Query focus: 'general' weather, 'outing' travel plan, or 'skincare' UV/humidity impact.",
    )
    time_scope: Literal["today", "tomorrow", "next_days"] = Field(
        default="today",
        description="Forecast horizon: 'today', 'tomorrow', or 'next_days'.",
    )


class SkinVaultSearchInput(BaseModel):
    """在 SkinVault 中执行成分药理、配伍禁忌与孕期安全红线混合检索的输入模型。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    query: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Skincare ingredient, mechanism, compatibility pair, or pregnancy safety query, e.g. '视黄醇 妊娠禁忌'.",
    )
    category: Literal[
        "all",
        "ingredient_pharmacology",
        "product_monograph",
        "clinical_guideline",
        "user_skin_history",
    ] = Field(
        default="all",
        description="Knowledge base category filter; defaults to 'all'.",
    )
    top_k: int = Field(
        default=3,
        ge=1,
        le=5,
        description="Number of relevant chunks to return (1..5).",
    )
    response_format: Literal["detailed", "concise"] = Field(
        default="detailed",
        description="'detailed' includes full text and scoring metadata; 'concise' caps snippet length at 160 chars.",
    )


class ProductIngredientLookupInput(BaseModel):
    """只读查询已确认单品成分专论档案的输入模型。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    brand: str = Field(
        ...,
        min_length=1,
        max_length=60,
        description="User-confirmed product brand, e.g. 'CeraVe'.",
    )
    product_name: str = Field(
        ...,
        min_length=1,
        max_length=80,
        description="User-confirmed product name, e.g. 'PM乳'.",
    )
    top_k: int = Field(
        default=3,
        ge=1,
        le=5,
        description="Number of monograph chunks to return (1..5).",
    )


def _fail_json(code: str, error: str, next_step: str = "") -> str:
    payload: dict[str, Any] = {"ok": False, "code": code, "error": error}
    if next_step:
        payload["next_step"] = next_step
    return json.dumps(payload, ensure_ascii=False)


def create_external_sources_server(
    *,
    weather_service: Any | None = None,
    skinvault_db: Any | None = None,
) -> FastMCP:
    """创建并装配暴露 Mojing 外部数据源与成分检索工具的 FastMCP 服务端实例。"""
    mcp = FastMCP(
        name="mojing_external_sources_mcp",
        instructions=(
            "Mojing external data sources server exposing read-only weather queries "
            "and SkinVault ingredient/pharmacology RAG retrieval."
        ),
        strict_input_validation=True,
    )
    retriever = SkinVaultRetriever(skinvault_db) if skinvault_db is not None else None

    @mcp.tool(
        name="mojing_weather_query",
        annotations={
            "title": "Mojing Weather Query",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def mojing_weather_query(
        location: str,
        focus: Literal["general", "outing", "skincare"] = "general",
        time_scope: Literal["today", "tomorrow", "next_days"] = "today",
    ) -> str:
        """查询国内指定城市或区县的实时天气，并返回对应的护肤防晒与保湿环境建议。"""
        if weather_service is None:
            return _fail_json(
                "weather_service_unconfigured",
                "实时天气服务未配置。",
                "检查 VOLCENGINE_SEARCH_API_URL 配置或告知用户暂时无法查询实时天气。",
            )
        parsed = WeatherQueryInput(
            location=location, focus=focus, time_scope=time_scope
        )
        try:
            payload = await weather_service.query(
                location=parsed.location,
                focus=parsed.focus,
                time_scope=parsed.time_scope,
            )
        except Exception as exc:
            logger.warning(
                "mojing_weather_query MCP call failed location={} err={}",
                parsed.location,
                exc,
            )
            return _fail_json(
                "weather_upstream_failed",
                f"实时天气查询失败: {exc}",
                "稍后重试，或诚实告知用户暂时无法获取实时天气，不要编造温度或紫外线指数。",
            )
        return json.dumps(payload, ensure_ascii=False, default=str)

    @mcp.tool(
        name="mojing_skinvault_search",
        annotations={
            "title": "Mojing SkinVault Pharmacology Search",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    )
    async def mojing_skinvault_search(
        query: str,
        category: Literal[
            "all",
            "ingredient_pharmacology",
            "product_monograph",
            "clinical_guideline",
            "user_skin_history",
        ] = "all",
        top_k: int = 3,
        response_format: Literal["detailed", "concise"] = "detailed",
    ) -> str:
        """在 SkinVault 知识库中混合检索成分药理功效、叠加配伍风险与孕哺期安全红线。"""
        if retriever is None:
            return _fail_json(
                "skinvault_db_unconfigured",
                "SkinVault 数据库未连接。",
                "检查 Postgres SkinVault 连接；不要在无检索依据下编造精确药理或浓度数值。",
            )
        parsed = SkinVaultSearchInput(
            query=query,
            category=category,
            top_k=top_k,
            response_format=response_format,
        )
        cat = None if parsed.category == "all" else parsed.category
        try:
            chunks = await retriever.search(
                query=parsed.query, category=cat, top_k=parsed.top_k
            )
        except Exception as exc:
            logger.warning(
                "mojing_skinvault_search MCP call failed query={} err={}",
                parsed.query,
                exc,
            )
            return _fail_json(
                "skinvault_query_failed",
                f"SkinVault 检索失败: {exc}",
                "可稍后重试或如实说明权威知识库当前不可用。",
            )
        payload = format_skinvault_search_payload(
            parsed.query,
            chunks,
            response_format=parsed.response_format,
        )
        return json.dumps(payload, ensure_ascii=False)

    @mcp.tool(
        name="mojing_product_ingredient_lookup",
        annotations={
            "title": "Mojing Product Ingredient Lookup",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    )
    async def mojing_product_ingredient_lookup(
        brand: str,
        product_name: str,
        top_k: int = 3,
    ) -> str:
        """在 SkinVault 中只读检索已确认护肤品的成分全表与安全专论(绝不写入或修改护肤柜)。"""
        try:
            parsed = ProductIngredientLookupInput(
                brand=brand, product_name=product_name, top_k=top_k
            )
        except ValidationError as exc:
            return _fail_json(
                "invalid_product_lookup_input",
                f"参数不合法: {exc.errors()[0].get('msg', 'invalid')}",
                "请提供用户已确认的品牌和产品名后再查询。",
            )
        if retriever is None:
            return _fail_json(
                "skinvault_db_unconfigured",
                "SkinVault 数据库未连接。",
                "如实告知用户暂时查不到该产品成分，不要编造成分表。",
            )
        query = f"{parsed.brand} {parsed.product_name}"
        try:
            chunks = await retriever.search(
                query=query, category="product_monograph", top_k=parsed.top_k
            )
        except Exception as exc:
            logger.warning(
                "mojing_product_ingredient_lookup failed query={} err={}", query, exc
            )
            return _fail_json(
                "product_lookup_failed",
                f"产品成分检索失败: {exc}",
                "可稍后重试或发起 research_skincare_product 调研；不要编造成分。",
            )
        payload = format_skinvault_search_payload(
            query, chunks, response_format="detailed"
        )
        payload["brand"] = parsed.brand
        payload["product_name"] = parsed.product_name
        if not chunks:
            payload["next_step"] = (
                "SkinVault 中没有该产品的成分档案；如用户需要，可调用 research_skincare_product 发起调研。"
            )
        return json.dumps(payload, ensure_ascii=False)

    return mcp


def create_external_sources_http_app(
    *,
    weather_service: Any | None = None,
    skinvault_db: Any | None = None,
    path: str = "/mcp",
) -> Any:
    """创建可独立部署的无状态 Streamable HTTP ASGI 应用实例。"""
    server = create_external_sources_server(
        weather_service=weather_service,
        skinvault_db=skinvault_db,
    )
    return server.http_app(
        path=path,
        transport="streamable-http",
        stateless_http=True,
        json_response=True,
    )


async def _run_cli(args: argparse.Namespace) -> None:
    from Mojing.config import (
        make_agent_postgres_kwargs,
        make_volcengine_search_api_key,
        make_volcengine_search_url,
        make_weather_timeout_s,
    )
    from Mojing.storage.postgres_database import PostgresDatabase

    weather_svc = VolcengineWeatherSearchService(
        api_url=make_volcengine_search_api_key()
        and make_volcengine_search_url()
        or make_volcengine_search_url(),
        api_key=make_volcengine_search_api_key(),
        timeout_s=make_weather_timeout_s(),
    )
    db = PostgresDatabase(**make_agent_postgres_kwargs())
    await db.open()
    try:
        mcp = create_external_sources_server(
            weather_service=weather_svc, skinvault_db=db
        )
        if args.transport == "stdio":
            await mcp.run_async(transport="stdio")
        else:
            await mcp.run_async(
                transport="streamable-http",
                host=args.host,
                port=args.port,
                path=args.path,
                stateless_http=True,
                json_response=True,
            )
    finally:
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Mojing external sources FastMCP server"
    )
    parser.add_argument(
        "--transport", choices=("streamable-http", "stdio"), default="streamable-http"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18791)
    parser.add_argument("--path", default="/mcp")
    args = parser.parse_args()
    asyncio.run(_run_cli(args))


if __name__ == "__main__":
    main()
