"""护肤柜产品调研与落柜工具。"""

from __future__ import annotations

from typing import Any

from loguru import logger

from simpleclaw.runtime.task_protocol import TaskEnvelope
from simpleclaw.tools.base import Tool, ToolResult
from Mojing.runtime.streams import MojingTaskStream
from Mojing.runtime.task_types import MojingTaskType
from Mojing.runtime.tool_results import json_tool_result, tool_no_change, tool_submitted
from Mojing.storage.image_repo import ImageRepository
from Mojing.storage.runtime_task_repo import RuntimeTaskRepository
from Mojing.storage.skincare_cabinet_repo import SkincareCabinetRepository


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
        raise ValueError("tenant_key is empty")
    return text


def _research_scope_key(*, tenant_key: str, brand: str, product_name: str) -> str:
    return f"{MojingTaskType.CABINET_PRODUCT_RESEARCH}:{tenant_key}:{brand}:{product_name}"


class ResearchSkincareProductTool(Tool):
    """按已确认的品牌/产品名发起产品资料导入调研。"""

    name = "research_skincare_product"
    description = (
        "当用户已经确认了护肤品的品牌和产品名称，并且你已经先调用过 "
        "lookup_skincare_cabinet_product_status，确认这款产品当前是 not_found，"
        "且用户明确表示希望继续调研这款产品时调用。"
        "工具会异步导入该产品资料，并以未落柜状态保存，后续可再确认是否正式加入护肤柜。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "brand": {"type": "string", "description": "用户已确认的产品品牌"},
            "product_name": {"type": "string", "description": "用户已确认的产品名称"},
            "usage_status": {
                "type": "string",
                "enum": ["using", "unopened", "finished"],
                "description": "用户当前这支产品的状态；未确认时可省略",
            },
        },
        "required": ["brand", "product_name"],
    }

    needs_followup = True
    execution_mode = "durable"
    tool_category = "async_task"
    durable_action = "submitted"

    def __init__(
        self,
        *,
        image_repo: ImageRepository,
    ) -> None:
        self._image_repo = image_repo
        self._tenant_key = "__default__"
        self._session_key = "cli:direct"
        self._origin_session_key = ""
        self._media: list[str] = []

    def set_context(
        self,
        *,
        tenant_key: str = "",
        session_key: str = "",
        origin_session_key: str = "",
        media: list[str] | None = None,
        **_: Any,
    ) -> None:
        if tenant_key:
            self._tenant_key = tenant_key
        if session_key:
            self._session_key = session_key
        self._origin_session_key = str(origin_session_key or "").strip()
        self._media = list(media or [])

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

    async def prepare_task(self, *, brand: str, product_name: str, usage_status: str | None = None) -> TaskEnvelope | ToolResult:
        try:
            user_id = _tenant_user_id(self._tenant_key)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", ok=False)

        image_url = ""
        if self._media:
            image_url = str(self._media[-1] or "").strip()
        if not image_url:
            image_url = await self._image_repo.get_latest(self._tenant_key) or ""

        payload = {
            "userId": user_id,
            "brand": str(brand or "").strip(),
            "productName": str(product_name or "").strip(),
            "imageUrl": image_url,
        }
        usage = _normalize_usage_status(usage_status)
        if usage:
            payload["usage_status"] = usage

        return TaskEnvelope(
            task_type=MojingTaskType.CABINET_PRODUCT_RESEARCH,
            payload=payload,
            stream=MojingTaskStream.CABINET_PRODUCT,
            tenant_key=self._tenant_key,
            session_key=self._session_key,
            scope_key=_research_scope_key(
                tenant_key=self._tenant_key,
                brand=payload["brand"],
                product_name=payload["productName"],
            ),
            service_role="mojing:skincare-cabinet:research",
        )

    async def on_task_submitted(self, task: TaskEnvelope, queue_id: str) -> None:
        logger.info(
            "research_skincare_product queued: tenant={} session={} task_id={} queue_id={}",
            self._tenant_key, self._session_key, task.task_id, queue_id,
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
                "请告诉用户我正在整理这款产品的信息，稍后确认后可以再决定是否加入护肤柜。"
            ),
        )


class ConfirmSkincareCabinetRecordTool(Tool):
    """把已调研产品正式标记为加入护肤柜。"""

    name = "confirm_skincare_cabinet_record"
    description = (
        "当用户明确同意把某个已调研产品正式加入护肤柜时调用。"
        "它会把该产品从未落柜状态改成已落柜。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "product_id": {
                "type": "integer",
                "description": "要正式加入护肤柜的产品ID",
            },
            "usage_status": {
                "type": "string",
                "enum": ["using", "unopened", "finished"],
                "description": "如用户这时补充了状态，可一并更新",
            },
        },
        "required": ["product_id"],
    }

    needs_followup = True
    execution_mode = "inline"
    tool_category = "sync_write"
    read_only = False

    def __init__(self, *, cabinet_repo: SkincareCabinetRepository) -> None:
        self._cabinet_repo = cabinet_repo
        self._tenant_key = "__default__"

    def set_context(self, *, tenant_key: str = "", **_: Any) -> None:
        if tenant_key:
            self._tenant_key = tenant_key

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        try:
            int(params.get("product_id"))
        except Exception:
            errors.append("product_id must be an integer")
        usage = params.get("usage_status")
        if usage is not None and _normalize_usage_status(str(usage)) is None:
            errors.append("usage_status must be one of using/unopened/finished")
        return errors

    async def execute(self, *, product_id: int, usage_status: str | None = None) -> ToolResult:
        try:
            user_id = _tenant_user_id(self._tenant_key)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", ok=False)

        existing = await self._cabinet_repo.get(product_id=int(product_id), user_id=user_id)
        if existing is None:
            return ToolResult(content="Error: skincare cabinet product not found", ok=False)
        if int(existing.get("in_cabinet") or 0) == 1:
            return tool_no_change(
                reason="already_in_cabinet",
                message_focus="这款产品已经在护肤柜里了，不要重复落柜。",
                product_id=int(product_id),
            )

        updated = await self._cabinet_repo.mark_in_cabinet(
            product_id=int(product_id),
            user_id=user_id,
            usage_status=_normalize_usage_status(usage_status),
        )
        if updated is None:
            return ToolResult(content="Error: failed to update skincare cabinet product", ok=False)
        return json_tool_result({
            "ok": True,
            "action": "succeeded",
            "product_id": int(product_id),
            "in_cabinet": 1,
            "brand": updated.get("brand"),
            "product_name": updated.get("product_name"),
            "message_focus": (
                "这款产品已经正式加入护肤柜。请告诉用户已收录成功；"
                "如果当前语境合适，可以自然询问是否需要让肌肤日记助手基于新入柜产品重新评估当前方案。"
            ),
        })


class LookupSkincareCabinetProductStatusTool(Tool):
    """查询某款产品之前是否已经看过、调研过或已经入柜。"""

    name = "lookup_skincare_cabinet_product_status"
    description = (
        "当用户已经确认了某款护肤品的品牌和产品名称后，应优先调用本工具。"
        "它会查询这款产品之前是否已经在护肤柜里、是否查过但未落柜、"
        "或是否已有调研任务仍在处理中。"
        "调用本工具后，再决定是否需要发起新的 research_skincare_product。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "brand": {"type": "string", "description": "用户已确认的产品品牌"},
            "product_name": {"type": "string", "description": "用户已确认的产品名称"},
        },
        "required": ["brand", "product_name"],
    }

    needs_followup = True
    execution_mode = "inline"
    tool_category = "sync_read"
    read_only = True

    def __init__(
        self,
        *,
        cabinet_repo: SkincareCabinetRepository,
        runtime_task_repo: RuntimeTaskRepository,
    ) -> None:
        self._cabinet_repo = cabinet_repo
        self._runtime_task_repo = runtime_task_repo
        self._tenant_key = "__default__"

    def set_context(self, *, tenant_key: str = "", **_: Any) -> None:
        if tenant_key:
            self._tenant_key = tenant_key

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        if not str(params.get("brand") or "").strip():
            errors.append("brand is required")
        if not str(params.get("product_name") or "").strip():
            errors.append("product_name is required")
        return errors

    async def execute(self, *, brand: str, product_name: str) -> ToolResult:
        try:
            user_id = _tenant_user_id(self._tenant_key)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", ok=False)

        clean_brand = str(brand or "").strip()
        clean_product_name = str(product_name or "").strip()

        product = await self._cabinet_repo.find_latest_by_name(
            user_id=user_id,
            brand=clean_brand,
            product_name=clean_product_name,
        )
        if product is not None:
            in_cabinet = int(product.get("in_cabinet") or 0)
            if in_cabinet == 1:
                return json_tool_result({
                    "ok": True,
                    "action": "succeeded",
                    "status": "already_in_cabinet",
                    "product_id": int(product["id"]),
                    "in_cabinet": 1,
                    "brand": product.get("brand"),
                    "product_name": product.get("product_name"),
                    "usage_status": product.get("usage_status"),
                    "message_focus": (
                        "这款产品之前已经记录过，并且已经在护肤柜里。"
                        "请优先基于柜内已有信息继续回答，不要重复发起调研。"
                    ),
                })
            return json_tool_result({
                "ok": True,
                "action": "succeeded",
                "status": "researched_not_recorded",
                "product_id": int(product["id"]),
                "in_cabinet": 0,
                "brand": product.get("brand"),
                "product_name": product.get("product_name"),
                "usage_status": product.get("usage_status"),
                "message_focus": (
                    "这款产品之前已经一起看过，资料也已经整理过，但还没正式加入护肤柜。"
                    "请自然告诉用户这一点，并根据当前语境决定是否询问要不要直接落柜。"
                ),
            })

        latest_task = await self._runtime_task_repo.find_latest_by_scope_key(
            tenant_key=self._tenant_key,
            task_type=MojingTaskType.CABINET_PRODUCT_RESEARCH,
            scope_key=_research_scope_key(
                tenant_key=self._tenant_key,
                brand=clean_brand,
                product_name=clean_product_name,
            ),
        )
        if latest_task is not None:
            task_status = str(latest_task.get("status") or "").strip().lower()
            if task_status in {"queued", "running", "wait_external"}:
                return json_tool_result({
                    "ok": True,
                    "action": "succeeded",
                    "status": "research_in_progress",
                    "runtime_task_status": task_status,
                    "task_id": str(latest_task.get("task_id") or ""),
                    "message_focus": (
                        "这款产品之前已经发起过调研，而且目前还在处理中。"
                        "请告诉用户不用重复发起，可以先说明结果还没回来。"
                    ),
                })
            if task_status == "failed":
                return json_tool_result({
                    "ok": True,
                    "action": "succeeded",
                    "status": "research_failed_recently",
                    "runtime_task_status": task_status,
                    "task_id": str(latest_task.get("task_id") or ""),
                    "message_focus": (
                        "这款产品之前发起过调研，但最近一次失败了。"
                        "请如实告诉用户，并在当前语境合适时询问是否要重新调研。"
                    ),
                })

        return json_tool_result({
            "ok": True,
            "action": "succeeded",
            "status": "not_found",
            "message_focus": (
                "这款产品之前还没有查到现成记录。"
                "请按当前护肤柜场景继续：如有必要，先确认开封/使用状态，再决定是否发起新的产品调研。"
            ),
        })
