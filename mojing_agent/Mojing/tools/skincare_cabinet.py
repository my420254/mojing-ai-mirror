from __future__ import annotations

import json
from typing import Any

from loguru import logger

from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_protocol import TaskEnvelope
from Mojing.runtime.task_types import MojingTaskType
from Mojing.runtime.tool_runtime.policies import time_window_dedupe
from Mojing.runtime.tool_runtime.results import json_tool_result
from Mojing.services.skincare_cabinet import CabinetQueryError
from Mojing.tools.base import Tool, ToolResult
from Mojing.tools.skincare_cabinet_mutations import (
    execute_confirm_cabinet_record,
    execute_delete_cabinet_product,
    execute_replace_cabinet_product,
)
from Mojing.tools.skincare_cabinet_schemas import (
    ListSkincareCabinetArgs,
    MutateSkincareCabinetArgs,
    _list_products_card,
    _list_products_empty_focus,
    _list_products_focus,
    _list_products_status,
    _normalize_usage_status,
    _product_id_value,
    _research_scope_key,
    _tenant_user_id,
)


async def _prepare_cabinet_research_task(
    *,
    image_repo: Any,
    runtime_task_repo: Any | None,
    quota_service: Any | None,
    dedupe_window_s: int,
    brand: str,
    product_name: str,
    usage_status: str | None = None,
    tenant_key: str = "",
    session_key: str = "",
    media: list[str] | None = None,
) -> TaskEnvelope | ToolResult:
    eff_tenant = str(tenant_key or "").strip()
    eff_session = str(session_key or "").strip()
    eff_media = list(media or [])
    try:
        user_id = _tenant_user_id(eff_tenant)
    except ValueError as exc:
        return ToolResult(content=f"Error: {exc}", ok=False)
    if user_id == "__default__":
        return ToolResult(
            content=(
                "Error: mutate_skincare_cabinet(research_and_add) missing tenant context; "
                "durable product research was not submitted."
            ),
            ok=False,
        )
    if quota_service is not None:
        q = await quota_service.check_and_consume(
            kind="cabinet_research", tenant_key=user_id
        )
        if not q.allowed:
            is_quota_full = str(q.reason or "").endswith("_daily_quota_exceeded")
            return json_tool_result(
                {
                    "ok": False,
                    "action": "rejected",
                    "status": "quota_exceeded" if is_quota_full else "service_unavailable",
                    "reason": q.reason,
                    "daily_used": q.used,
                    "daily_limit": q.limit,
                    "message_focus": (
                        f"状态：今日护肤品调研次数已满（{q.limit} 次/日），可明日再试或手动录入。"
                        if is_quota_full
                        else f"状态：产品调研配额服务暂不可用（{q.reason}），请稍后重试。"
                    ),
                }
            )
    if not eff_session or eff_session == "cli:direct":
        return ToolResult(
            content=(
                "Error: mutate_skincare_cabinet(research_and_add) missing session context; "
                "durable product research was not submitted."
            ),
            ok=False,
        )

    brand_text = str(brand or "").strip()
    product_text = str(product_name or "").strip()
    if not brand_text or not product_text:
        return ToolResult(
            content="Error: brand and product_name are required for research_and_add",
            ok=False,
        )
    if runtime_task_repo is not None:
        dedupe = await time_window_dedupe(
            runtime_task_repo=runtime_task_repo,
            tenant_key=eff_tenant,
            task_type=MojingTaskType.CABINET_PRODUCT_RESEARCH,
            dedupe_window_s=max(0, int(dedupe_window_s)),
            estimated_total_min=3,
            in_progress_focus=lambda elapsed, _remaining: (
                f"状态：约 {elapsed} 分钟前已提交【{brand_text} {product_text}】资料整理，仍在处理中（未入柜）。"
            ),
            same_request=lambda latest: (
                str((latest.get("payload") or {}).get("brand") or "").strip()
                == brand_text
                and str((latest.get("payload") or {}).get("productName") or "").strip()
                == product_text
            ),
        )
        if dedupe is not None:
            return dedupe

    image_url = ""
    if eff_media:
        image_url = str(eff_media[-1] or "").strip()
    if not image_url and eff_session:
        getter = getattr(image_repo, "get_latest_unconsumed_for_session", None)
        if callable(getter):
            image_url = await getter(eff_tenant, eff_session, max_age_minutes=15) or ""

    payload: dict[str, Any] = {
        "userId": user_id,
        "brand": brand_text,
        "productName": product_text,
        "imageUrl": image_url,
    }
    usage = _normalize_usage_status(usage_status)
    if usage:
        payload["usage_status"] = usage

    from Mojing.api.request_link import resolve_active_trace_id

    return TaskEnvelope(
        task_type=MojingTaskType.CABINET_PRODUCT_RESEARCH,
        payload=payload,
        stream=MojingTaskStream.CABINET_PRODUCT,
        tenant_key=eff_tenant,
        session_key=eff_session,
        trace_id=resolve_active_trace_id(),
        scope_key=_research_scope_key(
            tenant_key=eff_tenant,
            brand=brand_text,
            product_name=product_text,
        ),
        service_role="mojing:skincare-cabinet:research",
    )


class ListSkincareCabinetTool(Tool):

    name = "list_skincare_cabinet"
    description = "只读查询用户当前护肤柜产品清单或待入柜调研记录。"
    args_schema = ListSkincareCabinetArgs
    cacheable = False
    needs_followup = True
    execution_mode = "inline"
    read_only = True
    always_load = True
    should_defer = False
    tool_category = "sync_read"

    def __init__(self, *, cabinet_repo: Any) -> None:
        self._cabinet_repo = cabinet_repo

    async def execute(
        self,
        scope: str = "in_cabinet",
        limit: int = 5,
        tenant_key: str = "",
        **_: Any,
    ) -> ToolResult:
        try:
            user_id = _tenant_user_id(tenant_key)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", ok=False)

        safe_limit = max(1, min(int(limit or 5), 20))
        clean_scope = str(scope or "").strip() or "in_cabinet"
        try:
            records = await self._cabinet_repo.list_by_cabinet_scope(
                user_id=user_id,
                scope=clean_scope,
                limit=safe_limit,
            )
        except CabinetQueryError:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "failed",
                    "status": "query_failed",
                    "scope": clean_scope,
                    "count": 0,
                    "products": [],
                    "message_focus": "状态：护肤柜查询失败，请勿说柜空或编造产品，让用户稍后再试。",
                }
            )
        products = [
            {
                "product_id": _product_id_value(item.get("id")),
                "brand": item.get("brand") or "",
                "product_name": item.get("product_name") or "",
                "category": item.get("category") or "",
                "core_efficacy": item.get("core_efficacy") or [],
                "core_ingredients": item.get("core_ingredients") or [],
                "risk_ingredients": item.get("risk_ingredients") or [],
                "in_cabinet": int(item.get("in_cabinet") or 0),
                "usage_status": item.get("usage_status") or "using",
                "update_time": item.get("update_time"),
            }
            for item in records
        ]

        if not products:
            return json_tool_result(
                {
                    "ok": True,
                    "action": "succeeded",
                    "status": "empty",
                    "scope": clean_scope,
                    "count": 0,
                    "products": [],
                    "message_focus": _list_products_empty_focus(clean_scope),
                }
            )

        payload: dict[str, Any] = {
            "ok": True,
            "action": "succeeded",
            "status": _list_products_status(clean_scope),
            "scope": clean_scope,
            "count": len(products),
            "products": products,
            "message_focus": _list_products_focus(clean_scope, len(products)),
        }
        card = _list_products_card(clean_scope, products)
        if card is not None:
            payload["card"] = card
        return json_tool_result(payload)


class MutateSkincareCabinetTool(Tool):

    name = "mutate_skincare_cabinet"
    invalidates_tools = ["list_skincare_cabinet"]
    description = (
        "对护肤柜执行受控变更：research_and_add（调研）、confirm_record（确认入柜）、"
        "delete（发起删除确认卡）、replace（发起替换确认卡）。"
    )
    args_schema = MutateSkincareCabinetArgs
    needs_followup = True
    execution_mode = "inline"
    read_only = False
    should_defer = True
    tool_category = "sync_write"
    risk_level = "high"

    def __init__(
        self,
        *,
        cabinet_repo: Any,
        db: Any | None = None,
        image_repo: Any | None = None,
        runtime_task_repo: Any | None = None,
        runtime_services: Any | None = None,
        quota_service: Any | None = None,
        obligation_repo: Any | None = None,
        dedupe_window_s: int = 180,
    ) -> None:
        self._cabinet_repo = cabinet_repo
        self._db = db
        self._image_repo = image_repo
        self._runtime_task_repo = runtime_task_repo
        self._runtime_services = runtime_services
        self._quota_service = quota_service
        self._obligation_repo = obligation_repo
        self._dedupe_window_s = max(0, int(dedupe_window_s))

    async def execute(
        self,
        *,
        action: str,
        brand: str = "",
        product_name: str = "",
        product_id: str = "",
        new_brand: str = "",
        new_product_name: str = "",
        old_product_name: str = "",
        spec: str = "",
        category: str = "",
        reason: str = "",
        usage_status: str | None = None,
        tenant_key: str = "",
        session_key: str = "",
        origin_session_key: str = "",
        prompt_surface: str = "",
        user_confirmed: bool = False,
        media: list[str] | None = None,
        side_effect_buffer: Any | None = None,
        **_: Any,
    ) -> ToolResult:
        act = str(action or "").strip().lower()
        if act == "confirm_record":
            return await execute_confirm_cabinet_record(
                cabinet_repo=self._cabinet_repo,
                product_id=product_id,
                usage_status=usage_status,
                tenant_key=tenant_key,
                side_effect_buffer=side_effect_buffer,
            )
        if act == "delete":
            return await execute_delete_cabinet_product(
                cabinet_repo=self._cabinet_repo,
                db=self._db,
                product_id=product_id,
                brand=brand,
                product_name=product_name,
                reason=reason or "用户要求移出护肤柜",
                tenant_key=tenant_key,
                prompt_surface=prompt_surface,
                user_confirmed=user_confirmed,
                side_effect_buffer=side_effect_buffer,
            )
        if act == "replace":
            return await execute_replace_cabinet_product(
                cabinet_repo=self._cabinet_repo,
                db=self._db,
                old_product_id=product_id,
                old_brand=brand,
                old_product_name=old_product_name or product_name,
                new_brand=new_brand,
                new_product_name=new_product_name,
                spec=spec,
                category=category or "护肤品",
                reason=reason or "更换新护肤品",
                tenant_key=tenant_key,
                prompt_surface=prompt_surface,
                user_confirmed=user_confirmed,
                side_effect_buffer=side_effect_buffer,
            )
        if act == "research_and_add":
            clean_brand = str(brand or "").strip()
            clean_prod = str(product_name or "").strip()
            if (
                not media
                and (
                    not clean_brand
                    or clean_brand.lower() in {"未知", "待确认", "无", "unknown", "none", "n/a"}
                    or (clean_prod and clean_brand.lower() == clean_prod.lower())
                )
            ):
                return json_tool_result(
                    {
                        "ok": False,
                        "action": "need_brand_clarification",
                        "reason": "missing_brand",
                        "message_focus": "请问你想加入的这款产品具体是哪个品牌和完整名称呢？确认品牌后我再帮你添加到护肤柜。",
                    }
                )
            if self._image_repo is None:
                return ToolResult(
                    content=json.dumps(
                        {"ok": False, "error": "research_tool_unavailable"},
                        ensure_ascii=False,
                    ),
                    ok=False,
                )
            if self._runtime_services is None or not hasattr(
                self._runtime_services, "submit_task"
            ):
                return ToolResult(
                    content=json.dumps(
                        {"ok": False, "error": "runtime_services_unavailable"},
                        ensure_ascii=False,
                    ),
                    ok=False,
                )
            prepared = await _prepare_cabinet_research_task(
                image_repo=self._image_repo,
                runtime_task_repo=self._runtime_task_repo,
                quota_service=self._quota_service,
                dedupe_window_s=self._dedupe_window_s,
                brand=brand,
                product_name=product_name,
                usage_status=usage_status,
                tenant_key=tenant_key,
                session_key=session_key,
                media=media,
            )
            if isinstance(prepared, ToolResult):
                return prepared
            await self._runtime_services.submit_task(prepared)
            logger.info(
                "mutate_skincare_cabinet(research_and_add) queued: tenant={} session={} task_id={}",
                prepared.tenant_key,
                prepared.session_key,
                prepared.task_id,
            )
            if self._obligation_repo is not None and tenant_key:
                origin_session = str(origin_session_key or session_key or "").strip()
                try:
                    await self._obligation_repo.create_pending(
                        tenant_key=tenant_key,
                        session_key=origin_session or session_key,
                        action_type="confirm_skincare_cabinet_record",
                        dependency_type="cabinet_product_research_succeeded",
                        payload={
                            "source": "tool_explicit",
                            "origin_session_key": origin_session,
                            "dependency_ref_type": "runtime_task",
                            "dependency_ref_id": prepared.task_id,
                        },
                        evidence={
                            "user_message": f"{brand} {product_name}".strip(),
                            "dependency_ref_id": prepared.task_id,
                            "dependency_ref_type": "runtime_task",
                        },
                        dedupe_key=(
                            f"explicit:{tenant_key}:{prepared.task_id}:confirm_skincare_cabinet_record"
                        ),
                    )
                except Exception as exc:
                    logger.warning(
                        "mutate_skincare_cabinet obligation create_pending failed: tenant={} task_id={} err={}",
                        tenant_key,
                        prepared.task_id,
                        exc,
                    )
            return json_tool_result(
                {
                    "ok": True,
                    "action": "submitted",
                    "status": "submitted",
                    "task_id": prepared.task_id,
                    "message_focus": f"状态：已提交【{brand} {product_name}】资料调研（处理中未入柜，完成后自动入柜）。",
                }
            )
        return ToolResult(
            content=json.dumps(
                {"ok": False, "error": f"unsupported mutate_skincare_cabinet action: {act}"},
                ensure_ascii=False,
            ),
            ok=False,
        )
