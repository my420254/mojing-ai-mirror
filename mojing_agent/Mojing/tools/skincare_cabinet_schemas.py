from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator

from Mojing.delivery.cards import decision_card
from Mojing.runtime.task_types import MojingTaskType
from Mojing.runtime.tool_runtime.results import json_tool_result
from Mojing.tools.base import InjectedToolArg, ToolResult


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
        return "状态：未查到已调研待入柜产品；勿编造，可引导发产品图或品牌全名。"
    if scope == "all_researched":
        return "状态：暂无已调研产品记录。"
    return "状态：护肤柜暂无正式入柜产品；可询问用户手边在用产品名称或发包装图。"


def _list_products_focus(scope: str, count: int) -> str:
    if scope == "researched_not_recorded":
        if count == 1:
            return (
                "状态：查到 1 款已调研未入柜产品；"
                "须经用户确认后再调用 mutate_skincare_cabinet(action='confirm_record')。"
            )
        return "状态：查到多款已调研未入柜产品；请让用户确认具体哪一款后再入柜。"
    if scope == "all_researched":
        return "状态：已返回调研记录（注意区分 in_cabinet=1/0，只挑最相关的 1-3 款回答）。"
    return "状态：已返回在柜产品（只挑最相关的 1-3 款回答，勿整表复述）。"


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

    @field_validator("usage_status", mode="before")
    @classmethod
    def _coerce_usage_status(cls, value: Any) -> Any:
        if value is None or str(value).strip() == "":
            return None
        normalized = _normalize_usage_status(str(value))
        if normalized is None:
            raise ValueError("usage_status must be one of using/unopened/finished")
        return normalized
