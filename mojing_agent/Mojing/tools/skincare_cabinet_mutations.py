from __future__ import annotations

import re
from typing import Any

from Mojing.delivery.cards import info_card
from Mojing.runtime.tool_runtime.results import json_tool_result, tool_no_change
from Mojing.services.skincare_cabinet import CabinetQueryError
from Mojing.subagent.cabinet_hitl import (
    CABINET_HITL_ACTION_DELETE,
    CABINET_HITL_ACTION_REPLACE,
    create_cabinet_hitl_ticket,
)
from Mojing.tools.base import ToolResult
from Mojing.tools.skincare_cabinet_schemas import (
    _build_cabinet_hitl_confirmation,
    _format_cabinet_label,
    _normalize_usage_status,
    _product_id_value,
    _tenant_user_id,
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
        full_norm = (
            f"{b_norm}{n_norm}"
            if b_norm and b_norm not in n_norm
            else (n_norm or b_norm)
        )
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


async def execute_confirm_cabinet_record(
    *,
    cabinet_repo: Any,
    product_id: int | str,
    usage_status: str | None = None,
    tenant_key: str = "",
    side_effect_buffer: Any = None,
) -> ToolResult:
    try:
        user_id = _tenant_user_id(tenant_key)
    except ValueError as exc:
        return ToolResult(content=f"Error: {exc}", ok=False)

    pid = _product_id_value(product_id)
    try:
        existing = await cabinet_repo.get(product_id=pid, user_id=user_id)
    except CabinetQueryError:
        return json_tool_result(
            {
                "ok": False,
                "action": "failed",
                "status": "query_failed",
                "product_id": pid,
                "message_focus": "状态：护肤柜查询失败，请稍后重试。",
            }
        )
    if existing is None:
        return ToolResult(
            content="Error: skincare cabinet product not found", ok=False
        )
    if int(existing.get("in_cabinet") or 0) == 1:
        return tool_no_change(
            reason="already_in_cabinet",
            message_focus="状态：产品已在护肤柜中（无新增落柜）。",
            model_guidance="该产品已在护肤柜中，未产生新入柜动作。",
            product_id=pid,
        )

    normalized_usage = _normalize_usage_status(usage_status)
    if side_effect_buffer is not None:

        async def _commit_in_cabinet(payload: dict[str, Any]) -> None:
            await cabinet_repo.mark_in_cabinet(
                product_id=_product_id_value(payload["product_id"]),
                user_id=str(payload["user_id"]),
                usage_status=payload.get("usage_status"),
            )

        side_effect_buffer.stage(
            "mutate_skincare_cabinet:confirm_record",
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
        updated = await cabinet_repo.mark_in_cabinet(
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
                "message_focus": "状态：护肤柜写入失败，请稍后重试。",
            }
        )
    if updated is None:
        return ToolResult(
            content="Error: failed to update skincare cabinet product", ok=False
        )
    label = _format_cabinet_label(
        str(updated.get("brand") or ""), str(updated.get("product_name") or "")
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
                f"状态：已将【{label}】加入护肤柜。" if label else "状态：产品已加入护肤柜。"
            ),
            "card": info_card(
                card_id=f"skincare_cabinet:product:{pid}:recorded",
                source_kind="skincare_cabinet",
                title="已加入护肤柜",
                body="这款产品已经正式加入护肤柜。",
            ),
        }
    )


async def execute_delete_cabinet_product(
    *,
    cabinet_repo: Any,
    db: Any | None = None,
    product_id: int | str,
    brand: str = "",
    product_name: str = "",
    reason: str = "用完了",
    user_confirmed: bool = False,
    tenant_key: str = "",
    prompt_surface: str = "",
    side_effect_buffer: Any = None,
) -> ToolResult:
    try:
        user_id = _tenant_user_id(tenant_key)
    except ValueError as exc:
        return ToolResult(content=f"Error: {exc}", ok=False)

    pid = _product_id_value(product_id)
    try:
        existing = (
            await cabinet_repo.get(product_id=pid, user_id=user_id)
            if pid not in {0, "", "0"}
            else None
        )
        if existing is None and (brand or product_name):
            existing = await _resolve_in_cabinet_product_by_name(
                cabinet_repo,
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
                "message_focus": "状态：护肤柜查询失败，请稍后重试。",
            }
        )
    if existing is None:
        return json_tool_result(
            {
                "ok": False,
                "action": "not_found",
                "status": "not_found",
                "product_id": pid,
                "message_focus": "状态：护肤柜未找到该产品，请按现有产品调整建议。",
            }
        )

    brand_text = str(existing.get("brand") or "").strip()
    name_text = str(existing.get("product_name") or "").strip()
    label = (
        f"{brand_text} {name_text}".strip()
        or str(product_name or "").strip()
        or str(pid)
    )
    clean_reason = str(reason or "用完了").strip() or "用完了"

    if not user_confirmed:
        approval_id = f"skincare_cabinet:delete:{pid}"
        if db is not None and hasattr(db, "acquire"):
            await create_cabinet_hitl_ticket(
                db=db,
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
                f"状态：待用户确认移出【{label}】（未落库）。请按剩余产品给出策略并提示点击卡片「确认移出」或「先保留」。"
            ),
            device_message_focus=(
                f"状态：待语音确认移出【{label}】（未落库）。请口语询问直接说「确认移出」或「先保留」，勿提按钮或卡片。"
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
            await cabinet_repo.delete_product(
                user_id=str(payload["user_id"]),
                product_id=_product_id_value(payload["product_id"]),
            )

        side_effect_buffer.stage(
            "mutate_skincare_cabinet:delete",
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
                "message_focus": f"状态：已移出【{label}】。",
                "card": info_card(
                    card_id=f"skincare_cabinet:delete:{pid}:done",
                    source_kind="skincare_cabinet",
                    title="已移出护肤柜",
                    body=f"【{label}】已从护肤柜移出。",
                ),
            }
        )

    try:
        deleted = await cabinet_repo.delete_product(
            user_id=user_id, product_id=pid
        )
    except CabinetQueryError:
        return json_tool_result(
            {
                "ok": False,
                "action": "failed",
                "status": "delete_failed",
                "product_id": pid,
                "message_focus": "状态：移出护肤品失败，请稍后重试。",
            }
        )
    if not deleted:
        return json_tool_result(
            {
                "ok": False,
                "action": "not_found",
                "status": "not_found",
                "product_id": pid,
                "message_focus": "状态：该产品已不在护肤柜中。",
            }
        )
    return json_tool_result(
        {
            "ok": True,
            "action": "deleted",
            "status": "deleted",
            "product_id": pid,
            "product_name": label,
            "message_focus": f"状态：已移出【{label}】。",
            "card": info_card(
                card_id=f"skincare_cabinet:delete:{pid}:done",
                source_kind="skincare_cabinet",
                title="已移出护肤柜",
                body=f"【{label}】已从护肤柜移出。",
            ),
        }
    )


async def execute_replace_cabinet_product(
    *,
    cabinet_repo: Any,
    db: Any | None = None,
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
            existing = await cabinet_repo.get(
                user_id=user_id, product_id=_product_id_value(old_pid)
            )
        if existing is None and (old_brand or old_product_name):
            existing = await _resolve_in_cabinet_product_by_name(
                cabinet_repo,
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
                "message_focus": "状态：读取旧产品信息失败，请稍后重试。",
            }
        )

    if not old_pid or not clean_new_name:
        return json_tool_result(
            {
                "ok": False,
                "action": "invalid_input",
                "status": "invalid_input",
                "message_focus": "状态：缺少旧产品 ID 或新产品名称。",
            }
        )
    if not existing:
        return json_tool_result(
            {
                "ok": False,
                "action": "not_found",
                "status": "not_found",
                "old_product_id": old_pid,
                "message_focus": "状态：护肤柜未找到待替换的旧产品。",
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
        if db is not None and hasattr(db, "acquire"):
            await create_cabinet_hitl_ticket(
                db=db,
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
                f"状态：待用户确认将【{old_label}】替换为【{new_label}】（未落库）。请提示点击卡片「确认替换」或「先不换」。"
            ),
            device_message_focus=(
                f"状态：待语音确认将【{old_label}】替换为【{new_label}】（未落库）。请口语询问直接说「确认替换」或「先不换」，勿提按钮或卡片。"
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
            await cabinet_repo.replace_product(
                user_id=str(payload["user_id"]),
                old_product_id=str(payload["old_product_id"]),
                brand=str(payload["new_brand"]),
                product_name=str(payload["new_product_name"]),
                spec=str(payload["spec"]),
                category=str(payload["category"]),
            )

        side_effect_buffer.stage(
            "mutate_skincare_cabinet:replace",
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
                "message_focus": f"状态：已将【{old_label}】替换为【{new_label}】。",
                "card": info_card(
                    card_id=f"skincare_cabinet:replace:{old_pid}:done",
                    source_kind="skincare_cabinet",
                    title="已更新护肤柜产品",
                    body=f"已将【{old_label}】替换为【{new_label}】。",
                ),
            }
        )

    try:
        replaced = await cabinet_repo.replace_product(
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
                "message_focus": "状态：替换护肤品失败，请稍后重试。",
            }
        )
    if not replaced:
        return json_tool_result(
            {
                "ok": False,
                "action": "not_found",
                "status": "not_found",
                "old_product_id": old_pid,
                "message_focus": "状态：旧产品已不在护肤柜中，未执行替换。",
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
            "message_focus": f"状态：已将【{old_label}】替换为【{new_label}】。",
            "card": info_card(
                card_id=f"skincare_cabinet:replace:{old_pid}:done",
                source_kind="skincare_cabinet",
                title="已更新护肤柜产品",
                body=f"已将【{old_label}】替换为【{new_label}】。",
            ),
        }
    )
