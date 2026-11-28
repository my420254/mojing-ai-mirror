from __future__ import annotations

import json
import re
from typing import Annotated, Any, Literal

from loguru import logger
from pydantic import BaseModel, Field, field_validator

from Mojing.delivery.cards import decision_card, info_card, task_card
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_protocol import TaskEnvelope
from Mojing.runtime.task_types import MojingTaskType
from Mojing.runtime.tool_runtime.policies import time_window_dedupe
from Mojing.runtime.tool_runtime.results import (
    json_tool_result,
    tool_no_change,
    tool_submitted,
)
from Mojing.services.skincare_cabinet import (
    CabinetQueryError,
    SkincareCabinetServiceClient,
)
from Mojing.storage.image_repo import ImageRepository
from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
from Mojing.subagent.cabinet_hitl import (
    CABINET_HITL_ACTION_DELETE,
    CABINET_HITL_ACTION_REPLACE,
    create_cabinet_hitl_ticket,
)
from Mojing.tools.base import InjectedToolArg, Tool, ToolResult


def _normalize_usage_status(value: str | None) -> str | None:
    text = str(value or "").strip().lower()
    if not text:
        return None
    if text in {"using", "unopened", "finished"}:
        return text
    aliases = {
        "opened": "using",
        "open": "using",
        "used": "using",
    }
    return aliases.get(text)


def _tenant_user_id(tenant_key: str) -> str:
    text = str(tenant_key or "").strip()
    if not text:
        raise ValueError("tenant_key is required")
    return text


def _research_scope_key(*, tenant_key: str, brand: str, product_name: str) -> str:
    return (
        f"{MojingTaskType.CABINET_PRODUCT_RESEARCH}:{tenant_key}:{brand}:{product_name}"
    )


class ResearchSkincareProductArgs(BaseModel):
    brand: str = Field(..., description="用户已确认的产品品牌")
    product_name: str = Field(..., description="用户已确认的产品名称")
    usage_status: Literal["using", "unopened", "finished"] | None = Field(
        default=None,
        description="用户当前这支产品的状态；未确认时可省略",
    )
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")
    session_key: Annotated[str, InjectedToolArg] = Field(default="")
    origin_session_key: Annotated[str, InjectedToolArg] = Field(default="")
    media: Annotated[list[str], InjectedToolArg] = Field(default_factory=list)


class ConfirmSkincareCabinetRecordArgs(BaseModel):
    product_id: int | str = Field(
        ...,
        description="要正式加入护肤柜的产品ID；只能使用系统已确认的真实 product_id，不要猜测。",
    )
    usage_status: Literal["using", "unopened", "finished"] | None = Field(
        default=None,
        description="如用户这时补充了状态，可一并更新",
    )
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")
    side_effect_buffer: Annotated[Any, InjectedToolArg] = Field(default=None)

    @field_validator("usage_status", mode="before")
    @classmethod
    def _coerce_usage_status(cls, value: Any) -> Any:
        if value is None:
            return None
        normalized = _normalize_usage_status(str(value))
        if normalized is None:
            raise ValueError("usage_status must be one of using/unopened/finished")
        return normalized


class LookupSkincareCabinetProductStatusArgs(BaseModel):
    brand: str = Field(..., min_length=1, description="用户已确认的产品品牌")
    product_name: str = Field(..., min_length=1, description="用户已确认的产品名称")
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")

    @field_validator("brand", "product_name", mode="before")
    @classmethod
    def _strip_non_empty(cls, value: Any) -> str:
        return str(value or "").strip()


class ListSkincareCabinetProductsArgs(BaseModel):
    scope: Literal["in_cabinet", "researched_not_recorded", "all_researched"] = Field(
        default="in_cabinet",
        description=(
            "查询范围。默认 in_cabinet=正式入柜产品；"
            "researched_not_recorded=已调研完成但未入柜产品；"
            "all_researched=全部已调研产品。"
        ),
    )
    limit: int = Field(
        default=5,
        ge=1,
        le=20,
        description="最多返回的产品数量，默认 5，最多 20。",
    )
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")


class DeleteSkincareCabinetProductArgs(BaseModel):
    product_id: int | str = Field(
        ...,
        description="要移出护肤柜的产品 ID，必须来自 list_skincare_cabinet_products 或 lookup 的真实返回结果。",
    )
    product_name: str = Field(
        default="",
        description="产品品牌/名称，用于确认卡片展示。",
    )
    reason: str = Field(
        default="用完了",
        description="移出原因，如：用完了、闲置淘汰、准备替换新产品。",
    )
    user_confirmed: Annotated[bool, InjectedToolArg] = Field(default=False)
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")
    prompt_surface: Annotated[str, InjectedToolArg] = Field(default="")
    side_effect_buffer: Annotated[Any, InjectedToolArg] = Field(default=None)


class ReplaceSkincareCabinetProductArgs(BaseModel):
    old_product_id: int | str = Field(
        ...,
        description="需要被替换掉的旧产品 ID（来自 list_skincare_cabinet_products）。",
    )
    old_product_name: str = Field(
        default="",
        description="旧产品名称，用于向用户确认说明。",
    )
    new_brand: str = Field(
        default="",
        description="替换后的新产品品牌名。",
    )
    new_product_name: str = Field(
        ...,
        description="替换后的新产品完整名称。",
    )
    spec: str = Field(
        default="",
        description="新产品规格（如 50ml），未知可留空。",
    )
    category: str = Field(
        default="护肤品",
        description="新产品品类（如 洁面/精华/面霜/防晒）。",
    )
    reason: str = Field(
        default="更换新护肤品",
        description="替换原因，如：旧款用完换新、调整功效搭配。",
    )
    user_confirmed: Annotated[bool, InjectedToolArg] = Field(default=False)
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")
    prompt_surface: Annotated[str, InjectedToolArg] = Field(default="")
    side_effect_buffer: Annotated[Any, InjectedToolArg] = Field(default=None)


def _format_cabinet_label(brand: str, name: str, fallback: str = "") -> str:
    clean_brand = str(brand or "").strip()
    clean_name = str(name or "").strip()
    if clean_brand and clean_name and not clean_name.startswith(clean_brand):
        return f"{clean_brand} {clean_name}"
    return clean_name or clean_brand or str(fallback or "").strip()


def _build_cabinet_hitl_confirmation(
    *,
    prompt_surface: str,
    card_id: str,
    title: str,
    body: str,
    options: list[dict[str, Any]],
    app_message_focus: str,
    device_message_focus: str,
    extra: dict[str, Any],
) -> ToolResult:
    is_device = str(prompt_surface or "").strip().lower() == "device"
    payload: dict[str, Any] = {
        "ok": True,
        "action": "need_confirmation",
        "status": "awaiting_user_confirmation",
        "prompt_surface": "device" if is_device else "app",
        "requires_voice_confirmation": is_device,
        "message_focus": device_message_focus if is_device else app_message_focus,
        **extra,
    }
    if not is_device:
        payload["card"] = decision_card(
            card_id=card_id,
            source_kind="skincare_cabinet",
            title=title,
            body=body,
            options=options,
        )
    return json_tool_result(payload)


class ResearchSkincareProductTool(Tool):

    name = "research_skincare_product"
    description = (
        "当某款产品的身份已经明确，并且你已经判断需要继续查这款产品资料时调用。"
        "优先在 lookup_skincare_cabinet_product_status 返回 not_found，"
        "且用户明确表示希望继续调研这款产品时调用。"
        "如果只是确认了产品，或者用户只是回答了开封/使用状态，不要直接调用本工具。"
        "本工具异步发起资料调研，成功后自动加入护肤柜，无需再次确认入柜；submitted/queued/wait_external 仅表示任务已开始，不表示已经入柜。"
    )
    args_schema = ResearchSkincareProductArgs

    needs_followup = True
    execution_mode = "durable"
    tool_category = "async_task"
    durable_action = "submitted"

    def __init__(
        self,
        *,
        image_repo: ImageRepository,
        runtime_task_repo: RuntimeTaskRepository | None = None,
        dedupe_window_s: int = 180,
    ) -> None:
        self._image_repo = image_repo
        self._runtime_task_repo = runtime_task_repo
        self._dedupe_window_s = max(0, int(dedupe_window_s))
        self._quota_service: Any | None = None

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        if not str(params.get("brand") or "").strip():
            errors.append("brand is required")
        if not str(params.get("product_name") or "").strip():
            errors.append("product_name is required")
        usage = params.get("usage_status")
        if usage is not None and _normalize_usage_status(str(usage)) is None:
            errors.append("usage_status must be one of using/unopened/finished")
        return errors

    async def prepare_task(
        self,
        *,
        brand: str,
        product_name: str,
        usage_status: str | None = None,
        tenant_key: str = "",
        session_key: str = "",
        origin_session_key: str = "",
        media: list[str] | None = None,
        **_: Any,
    ) -> TaskEnvelope | ToolResult:
        eff_tenant = str(tenant_key or "").strip()
        eff_session = str(session_key or "").strip()
        eff_media = list(media or [])
        del origin_session_key
        try:
            user_id = _tenant_user_id(eff_tenant)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", ok=False)
        if user_id == "__default__":
            return ToolResult(
                content=(
                    "Error: research_skincare_product missing tenant context; "
                    "durable product research was not submitted."
                ),
                ok=False,
            )
        if self._quota_service is not None:
            q = await self._quota_service.check_and_consume(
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
                            f"今天护肤品调研次数已达上限（{q.limit} 次/日），请明天再试或直接手动录入护肤柜。"
                            if is_quota_full
                            else f"产品调研配额服务当前不可用（{q.reason}），请如实告知用户稍后重试，不要谎称今日次数已用完。"
                        ),
                    }
                )
        if not eff_session or eff_session == "cli:direct":
            return ToolResult(
                content=(
                    "Error: research_skincare_product missing session context; "
                    "durable product research was not submitted."
                ),
                ok=False,
            )

        brand_text = str(brand or "").strip()
        product_text = str(product_name or "").strip()
        if self._runtime_task_repo is not None:
            dedupe = await time_window_dedupe(
                runtime_task_repo=self._runtime_task_repo,
                tenant_key=eff_tenant,
                task_type=MojingTaskType.CABINET_PRODUCT_RESEARCH,
                dedupe_window_s=self._dedupe_window_s,
                estimated_total_min=3,
                in_progress_focus=lambda elapsed, remaining: (
                    f"约 {elapsed} 分钟前已经开始整理【{brand_text} {product_text}】的资料，还在处理中。"
                    "请告诉用户还在整理，不要说已经入柜，也不要再发起一次。"
                ),
                same_request=lambda latest: (
                    str((latest.get("payload") or {}).get("brand") or "").strip()
                    == brand_text
                    and str(
                        (latest.get("payload") or {}).get("productName") or ""
                    ).strip()
                    == product_text
                ),
            )
            if dedupe is not None:
                return dedupe

        image_url = ""
        if eff_media:
            image_url = str(eff_media[-1] or "").strip()
        if not image_url and eff_session:
            getter = getattr(
                self._image_repo, "get_latest_unconsumed_for_session", None
            )
            if callable(getter):
                image_url = (
                    await getter(eff_tenant, eff_session, max_age_minutes=15) or ""
                )

        payload = {
            "userId": user_id,
            "brand": str(brand or "").strip(),
            "productName": str(product_name or "").strip(),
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
                brand=payload["brand"],
                product_name=payload["productName"],
            ),
            service_role="mojing:skincare-cabinet:research",
        )

    async def on_task_submitted(self, task: TaskEnvelope, queue_id: str) -> None:
        logger.info(
            "research_skincare_product queued: tenant={} session={} task_id={} queue_id={}",
            task.tenant_key,
            task.session_key,
            task.task_id,
            queue_id,
        )

    def durable_result(self, task: TaskEnvelope, queue_id: str) -> ToolResult:
        brand = str(task.payload.get("brand") or "")
        product_name = str(task.payload.get("productName") or "")
        return tool_submitted(
            tool=self.name,
            task_id=task.task_id,
            queue_id=queue_id,
            runtime_task_status="queued",
            message_focus=(
                f"已开始调研【{brand} {product_name}】的产品资料。"
                "请告诉用户我正在整理这款产品的信息。当前任务只是已开始处理，不代表资料已经完成；此时不要要求补拍背面成分表，也不要调用入柜工具。"
                "Agent 发起的资料整理成功后会自动加入护肤柜，无需再次询问是否入柜。此时只说明完成后会自动入柜，不要说现在已经入柜，也不要额外安排确认入柜任务。"
            ),
            card=task_card(
                card_id=f"skincare_cabinet:task:{task.task_id}",
                source_kind="skincare_cabinet",
                title="护肤品资料",
                body=f"正在整理【{brand} {product_name}】的产品资料。",
                task_id=task.task_id,
                status="active",
                progress_percent=0,
                retryable=True,
            ),
        )


class ConfirmSkincareCabinetRecordTool(Tool):

    name = "confirm_skincare_cabinet_record"
    invalidates_tools = [
        "list_skincare_cabinet_products",
        "lookup_skincare_cabinet_product_status",
    ]
    description = (
        "这是一个真实写操作：会把产品正式加入护肤柜。"
        "仅当同时满足以下条件时才能调用："
        "1) 产品资料已经调研完成；"
        "2) 系统已经拿到真实 product_id；"
        "3) 当前 in_cabinet=0；"
        "4) 用户在当前语境中明确表示“要加入护肤柜/帮我加入护肤柜/收进护肤柜”。"
        "如果用户只是问“现在呢”“好了吗”“成分怎么样”，"
        "或者你只是看到了“资料已整理完成、当前未落柜”的提示，"
        "都不要直接调用本工具；这时应先询问用户是否要加入护肤柜。"
        "不要在 research 只是 submitted/queued/running/wait_external 时调用。"
        "不要猜测 product_id。"
    )
    args_schema = ConfirmSkincareCabinetRecordArgs

    needs_followup = True
    execution_mode = "inline"
    tool_category = "sync_write"
    read_only = False

    def __init__(self, *, cabinet_repo: SkincareCabinetServiceClient) -> None:
        self._cabinet_repo = cabinet_repo

    async def execute(
        self,
        *,
        product_id: int | str,
        usage_status: str | None = None,
        tenant_key: str = "",
        side_effect_buffer: Any = None,
        **_: Any,
    ) -> ToolResult:
        try:
            user_id = _tenant_user_id(tenant_key)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", ok=False)

        pid = _product_id_value(product_id)
        try:
            existing = await self._cabinet_repo.get(product_id=pid, user_id=user_id)
        except CabinetQueryError:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "failed",
                    "status": "query_failed",
                    "product_id": pid,
                    "message_focus": "护肤柜查询失败。不要说这款产品不存在，也不要重新入柜，请让用户稍后再试。",
                }
            )
        if existing is None:
            return ToolResult(
                content="Error: skincare cabinet product not found", ok=False
            )
        if int(existing.get("in_cabinet") or 0) == 1:
            return tool_no_change(
                reason="already_in_cabinet",
                message_focus="这款产品已经在护肤柜里了，不要重复落柜。",
                model_guidance=(
                    "这款产品已经在护肤柜里，没有产生新的入柜动作。"
                    "请告诉用户它已经在柜里，可直接按护肤柜记录继续处理；"
                    "不要说“刚刚已经帮你入柜成功”或暗示本轮完成了新的落柜。"
                ),
                product_id=pid,
            )

        normalized_usage = _normalize_usage_status(usage_status)
        if side_effect_buffer is not None:

            async def _commit_in_cabinet(payload: dict[str, Any]) -> None:
                await self._cabinet_repo.mark_in_cabinet(
                    product_id=_product_id_value(payload["product_id"]),
                    user_id=str(payload["user_id"]),
                    usage_status=payload.get("usage_status"),
                )

            side_effect_buffer.stage(
                "confirm_skincare_cabinet_record",
                {
                    "product_id": pid,
                    "user_id": user_id,
                    "usage_status": normalized_usage,
                },
                _commit_in_cabinet,
            )
            return json_tool_result(
                {
                    "ok": True,
                    "action": "succeeded",
                    "product_id": pid,
                    "in_cabinet": 1,
                    "brand": existing.get("brand"),
                    "product_name": existing.get("product_name"),
                    "staged": True,
                    "card": info_card(
                        card_id=f"skincare_cabinet:product:{pid}:recorded",
                        source_kind="skincare_cabinet",
                        title="已加入护肤柜",
                        body="这款产品已经正式加入护肤柜。",
                    ),
                }
            )

        try:
            updated = await self._cabinet_repo.mark_in_cabinet(
                product_id=pid,
                user_id=user_id,
                usage_status=normalized_usage,
            )
        except CabinetQueryError:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "failed",
                    "status": "query_failed",
                    "product_id": pid,
                    "message_focus": "护肤柜写入失败。不要说已经加入护肤柜，请让用户稍后再试。",
                }
            )
        if updated is None:
            return ToolResult(
                content="Error: failed to update skincare cabinet product", ok=False
            )
        return json_tool_result(
            {
                "ok": True,
                "action": "succeeded",
                "product_id": pid,
                "in_cabinet": 1,
                "brand": updated.get("brand"),
                "product_name": updated.get("product_name"),
                "message_focus": (
                    f"已将【{updated.get('brand') or ''} {updated.get('product_name') or ''}】正式加入护肤柜。"
                    if (updated.get("brand") or updated.get("product_name"))
                    else "这款产品已经正式加入护肤柜。"
                ),
                "card": info_card(
                    card_id=f"skincare_cabinet:product:{pid}:recorded",
                    source_kind="skincare_cabinet",
                    title="已加入护肤柜",
                    body="这款产品已经正式加入护肤柜。",
                ),
            }
        )


_CABINET_NAME_NORM_RE = re.compile(r"[\s()（）【】\[\]·・\-_/]+")


def _norm_cabinet_text(value: str) -> str:
    return _CABINET_NAME_NORM_RE.sub("", str(value or "").strip().lower())


async def _resolve_in_cabinet_product_by_name(
    cabinet_repo: Any,
    *,
    user_id: str,
    brand: str = "",
    product_name: str = "",
) -> dict[str, Any] | None:
    if not hasattr(cabinet_repo, "list_by_cabinet_scope"):
        return None
    clean_brand = str(brand or "").strip()
    clean_name = str(product_name or "").strip()
    if clean_brand and clean_name and clean_brand.lower() not in clean_name.lower():
        raw_query = f"{clean_brand} {clean_name}"
    else:
        raw_query = clean_name or clean_brand
    q_norm = _norm_cabinet_text(raw_query)
    if len(q_norm) < 2:
        return None
    items = await cabinet_repo.list_by_cabinet_scope(
        user_id=user_id, scope="in_cabinet", limit=20
    )
    if not items:
        return None
    exact: list[dict[str, Any]] = []
    partial: list[dict[str, Any]] = []
    for item in items:
        b_norm = _norm_cabinet_text(str(item.get("brand") or ""))
        n_norm = _norm_cabinet_text(str(item.get("product_name") or ""))
        full_norm = f"{b_norm}{n_norm}" if b_norm and b_norm not in n_norm else (n_norm or b_norm)
        if not full_norm:
            continue
        if q_norm in {full_norm, n_norm}:
            exact.append(item)
        elif q_norm in full_norm or (len(full_norm) >= 2 and full_norm in q_norm):
            partial.append(item)
    if len(exact) == 1:
        return exact[0]
    if not exact and len(partial) == 1:
        return partial[0]
    return None


class DeleteSkincareCabinetProductTool(Tool):

    name = "delete_skincare_cabinet_product"
    invalidates_tools = [
        "list_skincare_cabinet",
        "list_skincare_cabinet_products",
        "lookup_skincare_cabinet_product_status",
    ]
    description = (
        "从用户护肤柜中申请移出已用完或不再使用的产品。"
        "严格遵循服务端硬确认(HITL)：调用本工具会在服务端生成待确认审批单并返回确认卡片，"
        "同时请你结合柜里剩余产品直接给出更新后的护肤策略；"
        "用户确认后会由服务端直接原子落库，模型本身无权直接跳过确认执行删除。"
    )
    args_schema = DeleteSkincareCabinetProductArgs

    needs_followup = True
    execution_mode = "inline"
    tool_category = "sync_write"
    read_only = False

    def __init__(
        self,
        *,
        cabinet_repo: SkincareCabinetServiceClient,
        db: Any | None = None,
    ) -> None:
        self._cabinet_repo = cabinet_repo
        self._db = db

    async def execute(
        self,
        *,
        product_id: int | str,
        brand: str = "",
        product_name: str = "",
        reason: str = "用完了",
        user_confirmed: bool = False,
        tenant_key: str = "",
        prompt_surface: str = "",
        side_effect_buffer: Any = None,
        **_: Any,
    ) -> ToolResult:
        try:
            user_id = _tenant_user_id(tenant_key)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", ok=False)

        pid = _product_id_value(product_id)
        try:
            existing = (
                await self._cabinet_repo.get(product_id=pid, user_id=user_id)
                if pid not in {0, "", "0"}
                else None
            )
            if existing is None and (brand or product_name):
                existing = await _resolve_in_cabinet_product_by_name(
                    self._cabinet_repo,
                    user_id=user_id,
                    brand=brand,
                    product_name=product_name,
                )
                if existing is not None:
                    pid = _product_id_value(
                        existing.get("id") or existing.get("product_id")
                    )
        except CabinetQueryError:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "failed",
                    "status": "query_failed",
                    "product_id": pid,
                    "message_focus": "护肤柜查询失败，无法核对产品信息，请让用户稍后再试。",
                }
            )
        if existing is None:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "not_found",
                    "status": "not_found",
                    "product_id": pid,
                    "message_focus": "护肤柜里未找到这款产品，可能已不在柜中；请直接按现有产品为用户调整策略。",
                }
            )

        brand_text = str(existing.get("brand") or "").strip()
        name_text = str(existing.get("product_name") or "").strip()
        label = f"{brand_text} {name_text}".strip() or str(product_name or "").strip() or str(pid)
        clean_reason = str(reason or "用完了").strip() or "用完了"

        if not user_confirmed:
            approval_id = f"skincare_cabinet:delete:{pid}"
            if self._db is not None and hasattr(self._db, "acquire"):
                await create_cabinet_hitl_ticket(
                    db=self._db,
                    approval_id=approval_id,
                    user_id=user_id,
                    action_type=CABINET_HITL_ACTION_DELETE,
                    summary=f"申请将「{label}」从护肤柜移出(原因: {clean_reason})",
                    payload={
                        "product_id": pid,
                        "product_name": label,
                        "reason": clean_reason,
                    },
                )
            return _build_cabinet_hitl_confirmation(
                prompt_surface=prompt_surface,
                card_id=approval_id,
                title="确认移出这款护肤品吗？",
                body=f"【{label}】标记为“{clean_reason}”，确认后将从你的护肤柜中移出。",
                options=[
                    {
                        "option_id": "confirm_delete",
                        "label": "确认移出",
                        "action_type": "select",
                        "send_text": f"确认移出{label}",
                    },
                    {
                        "option_id": "keep",
                        "label": "先保留",
                        "action_type": "select",
                        "send_text": f"先保留{label}",
                    },
                ],
                app_message_focus=(
                    f"已核对【{label}】还在护肤柜中，并已在服务端挂起待确认审批单，尚未执行删除。"
                    "请先基于护肤柜里剩余产品直接给出更新后的护肤策略，"
                    f"再礼貌提醒用户在下方确认卡片中点击「确认移出」或「先保留」。"
                ),
                device_message_focus=(
                    f"已核对【{label}】还在护肤柜中，并已在服务端挂起待确认审批单，尚未执行删除。"
                    "请先基于护肤柜里剩余产品直接给出更新后的护肤策略，"
                    "再用口语自然询问用户：你直接在镜前说「确认移出」或「先保留」就行，不要提及点击按钮或卡片。"
                ),
                extra={
                    "approval_id": approval_id,
                    "product_id": pid,
                    "product_name": label,
                    "reason": clean_reason,
                },
            )

        if side_effect_buffer is not None:

            async def _commit_delete(payload: dict[str, Any]) -> None:
                await self._cabinet_repo.delete_product(
                    user_id=str(payload["user_id"]),
                    product_id=_product_id_value(payload["product_id"]),
                )

            side_effect_buffer.stage(
                "delete_skincare_cabinet_product",
                {"product_id": pid, "user_id": user_id},
                _commit_delete,
            )
            return json_tool_result(
                {
                    "ok": True,
                    "action": "deleted",
                    "status": "deleted",
                    "product_id": pid,
                    "product_name": label,
                    "staged": True,
                    "message_focus": f"已确认将【{label}】从护肤柜移出，后续护理方案将以现有保留产品为准。",
                    "card": info_card(
                        card_id=f"skincare_cabinet:delete:{pid}:done",
                        source_kind="skincare_cabinet",
                        title="已移出护肤柜",
                        body=f"【{label}】已从护肤柜移出。",
                    ),
                }
            )

        try:
            deleted = await self._cabinet_repo.delete_product(
                user_id=user_id, product_id=pid
            )
        except CabinetQueryError:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "failed",
                    "status": "delete_failed",
                    "product_id": pid,
                    "message_focus": "移出护肤品失败，请稍后重试。",
                }
            )
        if not deleted:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "not_found",
                    "status": "not_found",
                    "product_id": pid,
                    "message_focus": "该产品已不在护肤柜中。",
                }
            )
        return json_tool_result(
            {
                "ok": True,
                "action": "deleted",
                "status": "deleted",
                "product_id": pid,
                "product_name": label,
                "message_focus": f"已确认将【{label}】从护肤柜移出，后续护理方案将以现有保留产品为准。",
                "card": info_card(
                    card_id=f"skincare_cabinet:delete:{pid}:done",
                    source_kind="skincare_cabinet",
                    title="已移出护肤柜",
                    body=f"【{label}】已从护肤柜移出。",
                ),
            }
        )


class ReplaceSkincareCabinetProductTool(Tool):

    name = "replace_skincare_cabinet_product"
    cacheable = False
    description = (
        "当用户更换了新的护肤品并希望用新产品替换护肤柜里的旧产品时调用。"
        "必须先通过 list_skincare_cabinet_products 确认旧产品的真实 product_id。"
        "调用本工具会在服务端生成待确认审批单并返回确认卡片或语音提示，"
        "用户确认后由服务端直接原子完成替换，模型本身无权跳过确认直接改库。"
    )
    args_schema = ReplaceSkincareCabinetProductArgs

    needs_followup = True
    execution_mode = "inline"
    tool_category = "write"
    read_only = False

    def __init__(
        self,
        *,
        cabinet_repo: SkincareCabinetServiceClient,
        db: Any | None = None,
    ) -> None:
        self._cabinet_repo = cabinet_repo
        self._db = db

    async def execute(
        self,
        *,
        old_product_id: int | str,
        old_brand: str = "",
        old_product_name: str = "",
        new_brand: str = "",
        new_product_name: str,
        spec: str = "",
        category: str = "护肤品",
        reason: str = "更换新护肤品",
        user_confirmed: bool = False,
        tenant_key: str = "",
        prompt_surface: str = "",
        side_effect_buffer: Any = None,
        **_: Any,
    ) -> ToolResult:
        try:
            user_id = _tenant_user_id(tenant_key)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", ok=False)

        old_pid = str(_product_id_value(old_product_id) or "").strip()
        clean_brand = str(new_brand or "").strip()
        clean_new_name = str(new_product_name or "").strip()
        clean_spec = str(spec or "").strip()
        clean_category = str(category or "护肤品").strip() or "护肤品"
        clean_reason = str(reason or "更换新护肤品").strip() or "更换新护肤品"

        existing: dict[str, Any] | None = None
        try:
            if old_pid and old_pid != "0":
                existing = await self._cabinet_repo.get(
                    user_id=user_id, product_id=_product_id_value(old_pid)
                )
            if existing is None and (old_brand or old_product_name):
                existing = await _resolve_in_cabinet_product_by_name(
                    self._cabinet_repo,
                    user_id=user_id,
                    brand=old_brand,
                    product_name=old_product_name,
                )
                if existing is not None:
                    old_pid = str(
                        _product_id_value(existing.get("id") or existing.get("product_id"))
                        or ""
                    ).strip()
        except CabinetQueryError:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "failed",
                    "status": "query_failed",
                    "message_focus": "读取护肤柜旧产品信息失败，请稍后重试。",
                }
            )

        if not old_pid or not clean_new_name:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "invalid_input",
                    "status": "invalid_input",
                    "message_focus": "缺少旧产品 ID 或新产品名称，请先核对护肤柜列表后再确认替换。",
                }
            )
        if not existing:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "not_found",
                    "status": "not_found",
                    "old_product_id": old_pid,
                    "message_focus": "护肤柜里未找到要替换的旧产品，请先查询护肤柜确认现有产品。",
                }
            )

        old_label = _format_cabinet_label(
            str(existing.get("brand") or ""),
            str(existing.get("product_name") or ""),
            fallback=old_product_name or old_pid,
        )
        new_label = _format_cabinet_label(clean_brand, clean_new_name)

        if not user_confirmed:
            approval_id = f"skincare_cabinet:replace:{old_pid}"
            if self._db is not None and hasattr(self._db, "acquire"):
                await create_cabinet_hitl_ticket(
                    db=self._db,
                    approval_id=approval_id,
                    user_id=user_id,
                    action_type=CABINET_HITL_ACTION_REPLACE,
                    summary=f"申请将「{old_label}」替换为「{new_label}」(原因: {clean_reason})",
                    payload={
                        "old_product_id": old_pid,
                        "old_product_name": old_label,
                        "new_brand": clean_brand,
                        "new_product_name": clean_new_name,
                        "new_label": new_label,
                        "spec": clean_spec,
                        "category": clean_category,
                        "reason": clean_reason,
                    },
                )
            return _build_cabinet_hitl_confirmation(
                prompt_surface=prompt_surface,
                card_id=approval_id,
                title="确认替换护肤柜中的产品吗？",
                body=f"将【{old_label}】替换为【{new_label}】（原因：{clean_reason}）。",
                options=[
                    {
                        "option_id": "confirm_replace",
                        "label": "确认替换",
                        "action_type": "select",
                        "send_text": f"确认把{old_label}替换为{new_label}",
                    },
                    {
                        "option_id": "cancel_replace",
                        "label": "先不换",
                        "action_type": "select",
                        "send_text": f"先保留{old_label}不替换",
                    },
                ],
                app_message_focus=(
                    f"已核对旧产品【{old_label}】与新产品【{new_label}】，并已在服务端挂起待确认审批单，尚未执行替换。"
                    "请说明替换前后的护理衔接建议，并提醒用户在下方确认卡片中点击「确认替换」或「先不换」。"
                ),
                device_message_focus=(
                    f"已核对【{old_label}】将替换为【{new_label}】，并已在服务端挂起待确认审批单，尚未执行替换。"
                    "请先用口语简要说明替换后的护理重点，再明确询问用户："
                    f"「要帮你把【{old_label}】换成【{new_label}】吗？直接在镜前说『确认替换』或『先不换』就行。」"
                    "不要提及点击按钮或卡片。"
                ),
                extra={
                    "approval_id": approval_id,
                    "old_product_id": old_pid,
                    "old_product_name": old_label,
                    "new_brand": clean_brand,
                    "new_product_name": clean_new_name,
                    "new_label": new_label,
                    "spec": clean_spec,
                    "category": clean_category,
                    "reason": clean_reason,
                },
            )

        if side_effect_buffer is not None:

            async def _commit_replace(payload: dict[str, Any]) -> None:
                await self._cabinet_repo.replace_product(
                    user_id=str(payload["user_id"]),
                    old_product_id=str(payload["old_product_id"]),
                    brand=str(payload["new_brand"]),
                    product_name=str(payload["new_product_name"]),
                    spec=str(payload["spec"]),
                    category=str(payload["category"]),
                )

            side_effect_buffer.stage(
                "replace_skincare_cabinet_product",
                {
                    "user_id": user_id,
                    "old_product_id": old_pid,
                    "new_brand": clean_brand,
                    "new_product_name": clean_new_name,
                    "spec": clean_spec,
                    "category": clean_category,
                },
                _commit_replace,
            )
            return json_tool_result(
                {
                    "ok": True,
                    "action": "replaced",
                    "status": "replaced",
                    "staged": True,
                    "old_product_id": old_pid,
                    "old_product_name": old_label,
                    "new_brand": clean_brand,
                    "new_product_name": clean_new_name,
                    "new_label": new_label,
                    "message_focus": f"已确认将【{old_label}】替换为【{new_label}】，后续方案将按新产品为你搭配。",
                    "card": info_card(
                        card_id=f"skincare_cabinet:replace:{old_pid}:done",
                        source_kind="skincare_cabinet",
                        title="已更新护肤柜产品",
                        body=f"已将【{old_label}】替换为【{new_label}】。",
                    ),
                }
            )

        try:
            replaced = await self._cabinet_repo.replace_product(
                user_id=user_id,
                old_product_id=old_pid,
                brand=clean_brand,
                product_name=clean_new_name,
                spec=clean_spec,
                category=clean_category,
            )
        except CabinetQueryError:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "failed",
                    "status": "replace_failed",
                    "old_product_id": old_pid,
                    "message_focus": "替换护肤品失败，请稍后重试。",
                }
            )
        if not replaced:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "not_found",
                    "status": "not_found",
                    "old_product_id": old_pid,
                    "message_focus": "旧产品已不在护肤柜中，未执行替换。",
                }
            )
        return json_tool_result(
            {
                "ok": True,
                "action": "replaced",
                "status": "replaced",
                "old_product_id": old_pid,
                "old_product_name": old_label,
                "new_product": replaced,
                "new_label": new_label,
                "message_focus": f"已确认将【{old_label}】替换为【{new_label}】，后续方案将按新产品为你搭配。",
                "card": info_card(
                    card_id=f"skincare_cabinet:replace:{old_pid}:done",
                    source_kind="skincare_cabinet",
                    title="已更新护肤柜产品",
                    body=f"已将【{old_label}】替换为【{new_label}】。",
                ),
            }
        )


class LookupSkincareCabinetProductStatusTool(Tool):

    name = "lookup_skincare_cabinet_product_status"
    cacheable = False
    description = (
        "当你已经识别出某款护肤品的候选品牌和产品名称，并需要判断这款产品之前是否已经处理过时调用。"
        "它会查询这款产品之前是否已经在护肤柜里、是否查过但未落柜、"
        "或是否已有调研任务仍在处理中。"
        "在你决定是否发起新的 research_skincare_product 之前，应优先使用本工具判断历史状态。"
    )
    args_schema = LookupSkincareCabinetProductStatusArgs

    needs_followup = True
    execution_mode = "inline"
    tool_category = "sync_read"
    read_only = True

    def __init__(
        self,
        *,
        cabinet_repo: SkincareCabinetServiceClient,
        runtime_task_repo: RuntimeTaskRepository,
    ) -> None:
        self._cabinet_repo = cabinet_repo
        self._runtime_task_repo = runtime_task_repo

    async def execute(
        self,
        *,
        brand: str,
        product_name: str,
        tenant_key: str = "",
        **_: Any,
    ) -> ToolResult:
        try:
            user_id = _tenant_user_id(tenant_key)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", ok=False)

        clean_brand = str(brand or "").strip()
        clean_product_name = str(product_name or "").strip()

        try:
            product = await self._cabinet_repo.find_latest_by_name(
                user_id=user_id,
                brand=clean_brand,
                product_name=clean_product_name,
            )
        except CabinetQueryError:
            return json_tool_result(
                {
                    "ok": False,
                    "action": "failed",
                    "status": "query_failed",
                    "message_focus": "护肤柜查询失败。不要说之前没有这款产品的记录，也不要发起新的调研，请让用户稍后再试。",
                }
            )
        if product is not None:
            pid = _product_id_value(product.get("id"))
            in_cabinet = int(product.get("in_cabinet") or 0)
            if in_cabinet == 1:
                return json_tool_result(
                    {
                        "ok": True,
                        "action": "succeeded",
                        "status": "already_in_cabinet",
                        "product_id": pid,
                        "in_cabinet": 1,
                        "brand": product.get("brand"),
                        "product_name": product.get("product_name"),
                        "usage_status": product.get("usage_status"),
                        "message_focus": (
                            "这款产品之前已经记录过，并且已经在护肤柜里。"
                            "请优先基于柜内已有信息继续回答，不要重复发起调研。"
                        ),
                        "card": info_card(
                            card_id=f"skincare_cabinet:product:{pid}:recorded",
                            source_kind="skincare_cabinet",
                            title="已在护肤柜",
                            body="这款产品之前已经记录，并且已经在护肤柜里。",
                        ),
                    }
                )
            return json_tool_result(
                {
                    "ok": True,
                    "action": "succeeded",
                    "status": "researched_not_recorded",
                    "product_id": pid,
                    "in_cabinet": 0,
                    "brand": product.get("brand"),
                    "product_name": product.get("product_name"),
                    "usage_status": product.get("usage_status"),
                    "message_focus": (
                        "这款产品之前已经一起看过，资料也已经整理过，但还没正式加入护肤柜。"
                        "请自然告诉用户这一点，并根据当前语境决定是否询问要不要直接落柜。"
                    ),
                    "card": decision_card(
                        card_id=f"skincare_cabinet:product:{pid}:record",
                        source_kind="skincare_cabinet",
                        title="要把它加入护肤柜吗？",
                        body="资料已经整理过，但这款产品还没有正式入柜。",
                        options=[
                            {
                                "option_id": "add_to_cabinet",
                                "label": "加入护肤柜",
                                "action_type": "select",
                                "send_text": "帮我加入护肤柜",
                            },
                            {
                                "option_id": "view_details",
                                "label": "先看看资料",
                                "action_type": "select",
                                "send_text": "先看看这款产品资料",
                            },
                        ],
                    ),
                }
            )

        latest_task = await self._runtime_task_repo.find_latest_by_scope_key(
            tenant_key=user_id,
            task_type=MojingTaskType.CABINET_PRODUCT_RESEARCH,
            scope_key=_research_scope_key(
                tenant_key=user_id,
                brand=clean_brand,
                product_name=clean_product_name,
            ),
        )
        if latest_task is not None:
            task_status = str(latest_task.get("status") or "").strip().lower()
            if task_status in {"queued", "running", "wait_external"}:
                return json_tool_result(
                    {
                        "ok": True,
                        "action": "succeeded",
                        "status": "research_in_progress",
                        "runtime_task_status": task_status,
                        "task_id": str(latest_task.get("task_id") or ""),
                        "message_focus": (
                            "这款产品之前已经发起过调研，而且目前还在处理中。"
                            "请告诉用户不用重复发起，可以先说明结果还没回来；此时不要进入入柜步骤。"
                        ),
                        "card": task_card(
                            card_id=f"skincare_cabinet:task:{latest_task.get('task_id') or ''!s}",
                            source_kind="skincare_cabinet",
                            title="护肤品资料",
                            body=f"正在整理【{clean_brand} {clean_product_name}】的产品资料。",
                            task_id=str(latest_task.get("task_id") or "unknown"),
                            status="active",
                            progress_percent=int(
                                latest_task.get("progress_percent") or 0
                            ),
                            retryable=True,
                        ),
                    }
                )
            if task_status == "failed":
                return json_tool_result(
                    {
                        "ok": True,
                        "action": "succeeded",
                        "status": "research_failed_recently",
                        "runtime_task_status": task_status,
                        "task_id": str(latest_task.get("task_id") or ""),
                        "message_focus": (
                            "这款产品之前发起过调研，但最近一次失败了。"
                            "请如实告诉用户，并在当前语境合适时询问是否要重新调研。"
                        ),
                        "card": task_card(
                            card_id=f"skincare_cabinet:task:{latest_task.get('task_id') or ''!s}",
                            source_kind="skincare_cabinet",
                            title="护肤品资料调研失败",
                            body="这款产品的资料还没有整理成功，可以重新调研。",
                            task_id=str(latest_task.get("task_id") or "unknown"),
                            status="failed",
                            retryable=True,
                            primary_action_type="retry",
                            primary_label="重新调研",
                            secondary_action_type="dismiss",
                            secondary_label="关掉",
                        ),
                    }
                )

        return json_tool_result(
            {
                "ok": True,
                "action": "succeeded",
                "status": "not_found",
                "message_focus": (
                    "这款产品之前还没有查到现成记录。"
                    "请按当前护肤柜场景继续：优先询问用户是否需要继续调研或整理资料。"
                    "如果用户已经说明开封/使用状态，或当前图片能明显推断产品已开封/在用，"
                    "例如管身被挤压、包装已打开、有残留或明显使用痕迹，只问是否要帮她查资料，"
                    "不要再确认开封或在用状态。只有用户想维护护肤柜且资产状态无法从话语或图片判断时，才轻量确认在用/未拆封。"
                    "不要说已经开始搜索，不要直接进入入柜步骤。"
                ),
                "card": decision_card(
                    card_id=f"skincare_cabinet:product:{clean_brand}:{clean_product_name}:research",
                    source_kind="skincare_cabinet",
                    title="要继续整理这款产品吗？",
                    body="还没有查到这款产品的现成资料。",
                    options=[
                        {
                            "option_id": "research",
                            "label": "继续调研",
                            "action_type": "select",
                            "send_text": f"继续调研{clean_brand} {clean_product_name}",
                        },
                        {
                            "option_id": "skip",
                            "label": "暂时不要",
                            "action_type": "select",
                            "send_text": "暂时不用调研",
                        },
                    ],
                ),
            }
        )


class ListSkincareCabinetProductsTool(Tool):

    name = "list_skincare_cabinet_products"
    cacheable = False
    description = (
        "查询用户护肤柜产品列表。默认 scope=in_cabinet 返回正式入柜产品。"
        "若上下文【当前护肤柜在用清单】已提供完整清单，且用户只是问“柜里有什么/我都有什么/今天用什么”，直接回答勿重复调用；"
        "仅在需查未入柜调研产品(scope=researched_not_recorded)、执行删除/替换前获取 product_id、或上下文未提供清单时调用。"
    )
    args_schema = ListSkincareCabinetProductsArgs

    needs_followup = True
    execution_mode = "inline"
    tool_category = "sync_read"
    read_only = True

    def __init__(self, *, cabinet_repo: SkincareCabinetServiceClient) -> None:
        self._cabinet_repo = cabinet_repo

    async def execute(
        self,
        *,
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
                    "message_focus": "护肤柜查询失败。不要说护肤柜是空的，也不要编造产品，请让用户稍后再试。",
                }
            )
        products: list[dict[str, Any]] = []
        for item in records:
            products.append(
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
            )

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

        payload = {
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


def _list_products_status(scope: str) -> str:
    if scope == "researched_not_recorded":
        return "has_researched_not_recorded"
    if scope == "all_researched":
        return "has_researched_products"
    return "has_products"


def _cabinet_product_ref(product: dict[str, Any]) -> str:
    raw = str(product.get("product_id") or "").strip()
    if raw in {"", "0", "None"}:
        return ""
    return raw


def _list_products_card(
    scope: str, products: list[dict[str, Any]]
) -> dict[str, Any] | None:
    if scope != "researched_not_recorded" or not products:
        return None
    if len(products) == 1:
        product = products[0]
        product_id = _cabinet_product_ref(product)
        brand = str(product.get("brand") or "").strip()
        product_name = str(product.get("product_name") or "").strip()
        if not product_id:
            return None
        return decision_card(
            card_id=f"skincare_cabinet:product:{product_id}:record",
            source_kind="skincare_cabinet",
            title="要把它加入护肤柜吗？",
            body=f"【{brand} {product_name}】资料已经整理过，但还没有正式入柜。",
            options=[
                {
                    "option_id": "add_to_cabinet",
                    "label": "加入护肤柜",
                    "action_type": "select",
                    "send_text": "帮我加入护肤柜",
                },
                {
                    "option_id": "skip",
                    "label": "先不用",
                    "action_type": "select",
                    "send_text": "先不用入柜",
                },
            ],
        )
    options = []
    for product in products[:4]:
        product_id = _cabinet_product_ref(product)
        brand = str(product.get("brand") or "").strip()
        product_name = str(product.get("product_name") or "").strip()
        if not product_id:
            continue
        label = f"{brand} {product_name}".strip() or f"产品 {product_id}"
        options.append(
            {
                "option_id": f"add:{product_id}",
                "label": label,
                "action_type": "select",
                "send_text": f"把{label}加入护肤柜",
            }
        )
    if len(options) < 2:
        return None
    return decision_card(
        card_id=f"skincare_cabinet:unrecorded:{options[0]['option_id']}:{options[1]['option_id']}",
        source_kind="skincare_cabinet",
        title="要入柜哪一款？",
        body="有几款产品已经整理完资料，但还没有正式入柜。",
        options=options,
    )


def _list_products_empty_focus(scope: str) -> str:
    if scope == "researched_not_recorded":
        return (
            "当前没有查到已调研完成但未入柜的产品。"
            "请不要编造产品，也不要引用其他渠道的产品。"
            "如果用户只是想添加化妆品但没有指向已调研的那一款，引导拍照识别包装，或手动录入品牌和产品名。"
        )
    if scope == "all_researched":
        return (
            "当前没有查到已调研产品记录。"
            "请不要编造用户调研过的产品；如果用户想查某款产品，先让她提供产品名或产品图。"
        )
    return (
        "当前没有查到用户护肤柜里已正式入柜的产品。"
        "请不要编造用户已有产品；如果用户想按手边产品安排护肤，轻量询问她现在手边有哪些产品，发名字或产品图都可以。"
    )


def _list_products_focus(scope: str, count: int) -> str:
    if scope == "researched_not_recorded":
        if count == 1:
            return (
                "已查到最近一款调研完成但未入柜的产品。"
                "如果用户只是说“刚刚那个/之前那款”，请先确认是不是这款产品；"
                "确认后才能调用 confirm_skincare_cabinet_record，不要直接落柜。"
            )
        return (
            "已查到多款调研完成但未入柜的产品。"
            "请让用户确认要入柜的是哪一款；不要替用户选择，也不要直接调用入柜工具。"
        )
    if scope == "all_researched":
        return (
            "已查到用户调研过的产品。"
            "请按当前问题挑相关的 1-3 个产品使用；不要把未入柜产品说成已经在护肤柜里。"
        )
    return (
        "已查到用户护肤柜里的已入柜产品。"
        "请按当前问题挑相关的 1-3 个产品使用，不要机械复述整份清单；"
        "如果信息不足以判断肤况，保留边界，不要把产品搭配说成确定治疗方案。"
    )


def _product_id_value(raw: Any) -> int | str:
    text = str(raw or "").strip()
    if text.isdigit():
        return int(text)
    return text or 0


class ListSkincareCabinetArgs(BaseModel):
    scope: Literal["in_cabinet", "researched_not_recorded", "all_researched"] = Field(
        default="in_cabinet",
        description="in_cabinet=已入柜在用；researched_not_recorded=已调研待确认；all_researched=全部调研记录。",
    )
    limit: int = Field(default=5, ge=1, le=20, description="最多返回条数。")
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")


class ListSkincareCabinetTool(Tool):

    name = "list_skincare_cabinet"
    description = "只读查询用户当前护肤柜产品清单或待入柜调研记录。"
    args_schema = ListSkincareCabinetArgs
    read_only = True
    always_load = True
    should_defer = False
    tool_category = "sync_read"

    def __init__(self, *, cabinet_repo: Any) -> None:
        self._inner = ListSkincareCabinetProductsTool(cabinet_repo=cabinet_repo)

    async def execute(
        self,
        scope: str = "in_cabinet",
        limit: int = 5,
        tenant_key: str = "",
        **kwargs: Any,
    ) -> ToolResult:
        return await self._inner.execute(
            scope=scope, limit=limit, tenant_key=tenant_key, **kwargs
        )


class MutateSkincareCabinetArgs(BaseModel):
    action: Literal["research_and_add", "confirm_record", "delete", "replace"] = Field(
        ...,
        description="research_and_add=调研新产品；confirm_record=确认入柜；delete=删除；replace=替换。",
    )
    brand: str = Field(default="", description="品牌名。")
    product_name: str = Field(default="", description="产品名。")
    product_id: str = Field(default="", description="已有产品 ID。")
    new_brand: str = Field(default="", description="替换后的新品牌。")
    new_product_name: str = Field(default="", description="替换后的新产品名。")
    old_product_name: str = Field(default="", description="旧产品名称。")
    spec: str = Field(default="", description="产品规格。")
    category: str = Field(default="", description="产品品类。")
    reason: str = Field(default="", description="删除或替换原因。")
    usage_status: str | None = Field(default=None, description="使用状态。")
    tenant_key: Annotated[str, InjectedToolArg] = Field(default="")
    session_key: Annotated[str, InjectedToolArg] = Field(default="")
    origin_session_key: Annotated[str, InjectedToolArg] = Field(default="")
    prompt_surface: Annotated[str, InjectedToolArg] = Field(default="")
    user_confirmed: Annotated[bool, InjectedToolArg] = Field(default=False)
    media: Annotated[list[str], InjectedToolArg] = Field(default_factory=list)
    side_effect_buffer: Annotated[Any, InjectedToolArg] = Field(default=None)


class MutateSkincareCabinetTool(Tool):

    name = "mutate_skincare_cabinet"
    description = (
        "对护肤柜执行受控变更：research_and_add（调研）、confirm_record（确认入柜）、"
        "delete（发起删除确认卡）、replace（发起替换确认卡）。"
    )
    args_schema = MutateSkincareCabinetArgs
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
    ) -> None:
        self._cabinet_repo = cabinet_repo
        self._db = db
        self._runtime_services = runtime_services
        self._obligation_repo = obligation_repo
        self._confirm_tool = ConfirmSkincareCabinetRecordTool(cabinet_repo=cabinet_repo)
        self._delete_tool = DeleteSkincareCabinetProductTool(
            cabinet_repo=cabinet_repo, db=db
        )
        self._replace_tool = ReplaceSkincareCabinetProductTool(
            cabinet_repo=cabinet_repo, db=db
        )
        self._research_tool = (
            ResearchSkincareProductTool(
                image_repo=image_repo, runtime_task_repo=runtime_task_repo
            )
            if image_repo is not None
            else None
        )
        if self._research_tool is not None and quota_service is not None:
            self._research_tool._quota_service = quota_service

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
        **kwargs: Any,
    ) -> ToolResult:
        act = str(action or "").strip().lower()
        if act == "confirm_record":
            return await self._confirm_tool.execute(
                product_id=product_id,
                usage_status=usage_status,
                tenant_key=tenant_key,
                session_key=session_key,
                side_effect_buffer=side_effect_buffer,
                **kwargs,
            )
        if act == "delete":
            return await self._delete_tool.execute(
                product_id=product_id,
                brand=brand,
                product_name=product_name,
                reason=reason or "用户要求移出护肤柜",
                tenant_key=tenant_key,
                session_key=session_key,
                origin_session_key=origin_session_key,
                prompt_surface=prompt_surface,
                user_confirmed=user_confirmed,
                side_effect_buffer=side_effect_buffer,
                **kwargs,
            )
        if act == "replace":
            return await self._replace_tool.execute(
                old_product_id=product_id,
                old_brand=brand,
                old_product_name=old_product_name or product_name,
                new_brand=new_brand,
                new_product_name=new_product_name,
                spec=spec,
                category=category or "护肤品",
                reason=reason or "更换新护肤品",
                tenant_key=tenant_key,
                session_key=session_key,
                origin_session_key=origin_session_key,
                prompt_surface=prompt_surface,
                user_confirmed=user_confirmed,
                side_effect_buffer=side_effect_buffer,
                **kwargs,
            )
        if act == "research_and_add":
            if self._research_tool is None:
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
            quota_svc = getattr(self, "_quota_service", None)
            if quota_svc is not None and self._research_tool._quota_service is None:
                self._research_tool._quota_service = quota_svc
            prepared = await self._research_tool.prepare_task(
                brand=brand,
                product_name=product_name,
                usage_status=usage_status,
                tenant_key=tenant_key,
                session_key=session_key,
                origin_session_key=origin_session_key,
                media=media,
                **kwargs,
            )
            if isinstance(prepared, ToolResult):
                return prepared
            await self._runtime_services.submit_task(prepared)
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
                    "message_focus": f"已提交【{brand} {product_name}】的成分调研任务。",
                }
            )
        return ToolResult(
            content=json.dumps(
                {"ok": False, "error": f"unsupported mutate_skincare_cabinet action: {act}"},
                ensure_ascii=False,
            ),
            ok=False,
        )
