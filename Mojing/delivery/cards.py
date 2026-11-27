"""Agent 与 Go Backend 边界上使用的版本化功能卡片(Function Card)契约定义。

卡片仅承载纯粹的业务语义数据，前端小程序独立掌握视觉布局；此处严格白名单校验
可防止敏感凭据、任意前端布局字段以及不稳定选项结构外泄至公开消息投影流。
"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

CARD_SCHEMA_VERSION = "1"
CARD_KINDS = frozenset({"info", "decision", "task", "result"})
CARD_VARIANTS = frozenset({"default", "summary_collapsed", "result_collapsed"})
CARD_SOURCE_KINDS = frozenset(
    {"system", "deep_report", "skin_diary", "skincare_cabinet"}
)
CARD_ACTION_TYPES = frozenset(
    {
        "acknowledge",
        "select",
        "view_progress",
        "view_result",
        "retry",
        "cancel",
        "dismiss",
    }
)
MAX_CARD_BYTES = 64 * 1024


def normalize_card(value: Any, *, required: bool = False) -> dict[str, Any] | None:
    """校验证件化卡片结构并返回深拷贝隔离的规范化卡片字典。"""
    if value is None:
        if required:
            raise ValueError("card is required")
        return None
    if not isinstance(value, dict):
        raise ValueError("card must be a JSON object")

    card = deepcopy(value)
    if str(card.get("schema_version") or "").strip() != CARD_SCHEMA_VERSION:
        raise ValueError("card.schema_version must be '1'")
    for field in ("card_id", "card_kind", "source_kind", "title"):
        if not str(card.get(field) or "").strip():
            raise ValueError(f"card.{field} is required")
    if card["card_kind"] not in CARD_KINDS:
        raise ValueError(f"unsupported card.card_kind: {card['card_kind']}")
    if card["source_kind"] not in CARD_SOURCE_KINDS:
        raise ValueError(f"unsupported card.source_kind: {card['source_kind']}")

    variant = str(card.get("variant") or "default").strip()
    if variant not in CARD_VARIANTS:
        raise ValueError(f"unsupported card.variant: {variant}")
    card["variant"] = variant
    card["title"] = str(card["title"]).strip()
    card["body"] = str(card.get("body") or "").strip()
    card["label"] = str(card.get("label") or "").strip()

    options = card.get("options")
    if options is None:
        card["options"] = []
    elif isinstance(options, list):
        card["options"] = [
            _normalize_option(option, index) for index, option in enumerate(options)
        ]
    else:
        raise ValueError("card.options must be an array")
    if card["card_kind"] == "decision" and len(card["options"]) < 2:
        raise ValueError("decision card requires at least two options")
    status = str(card.get("decision_status") or "").strip()
    if status and status not in {"pending", "done"}:
        raise ValueError(f"unsupported card.decision_status: {status}")
    if card.get("selected_option_id") is not None:
        card["selected_option_id"] = str(card.get("selected_option_id") or "").strip()

    for field in ("primary_action", "secondary_action"):
        action = card.get(field)
        if action is not None:
            card[field] = _normalize_action(action, field)

    if "task" in card:
        if not isinstance(card["task"], dict):
            raise ValueError("card.task must be a JSON object")
        card["task"] = _normalize_task(card["task"])
    if "result" in card:
        if not isinstance(card["result"], dict):
            raise ValueError("card.result must be a JSON object")
        card["result"] = _normalize_result(card["result"])
    if card["card_kind"] == "task" and "task" not in card:
        raise ValueError("task card requires card.task")
    if card["card_kind"] == "result" and "result" not in card:
        raise ValueError("result card requires card.result")

    encoded = json.dumps(card, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(encoded.encode("utf-8")) > MAX_CARD_BYTES:
        raise ValueError(f"card exceeds {MAX_CARD_BYTES} bytes")
    return card


def task_card(
    *,
    card_id: str,
    source_kind: str,
    title: str,
    body: str,
    task_id: str,
    status: str = "active",
    progress_percent: int = 0,
    stage: str = "",
    external_task_id: str = "",
    retryable: bool = True,
    variant: str = "default",
    primary_action_type: str = "view_progress",
    primary_label: str = "查看具体过程",
    secondary_action_type: str = "",
    secondary_label: str = "",
) -> dict[str, Any]:
    primary_action = {"action_type": primary_action_type, "label": primary_label}
    secondary_action = None
    if secondary_action_type and secondary_label:
        secondary_action = {
            "action_type": secondary_action_type,
            "label": secondary_label,
        }
    elif status == "active":
        secondary_action = {"action_type": "cancel", "label": "取消"}
    return normalize_card(
        {
            "schema_version": CARD_SCHEMA_VERSION,
            "card_id": card_id,
            "card_kind": "task",
            "source_kind": source_kind,
            "variant": variant,
            "title": title,
            "body": body,
            "primary_action": primary_action,
            "secondary_action": secondary_action,
            "task": {
                "task_id": task_id,
                "external_task_id": external_task_id or None,
                "status": status,
                "stage": stage,
                "progress_percent": max(0, min(100, int(progress_percent))),
                "retryable": bool(retryable),
            },
        },
        required=True,
    )  # type: ignore[return-value]


def result_card(
    *,
    card_id: str,
    source_kind: str,
    title: str,
    body: str,
    task_id: str,
    result_id: str,
    content_id: str = "",
    detail_url: str = "",
    variant: str = "result_collapsed",
) -> dict[str, Any]:
    if not str(result_id or "").strip() and not str(content_id or "").strip():
        raise ValueError("result card requires result_id or content_id")
    return normalize_card(
        {
            "schema_version": CARD_SCHEMA_VERSION,
            "card_id": card_id,
            "card_kind": "result",
            "source_kind": source_kind,
            "variant": variant,
            "title": title,
            "body": body,
            "primary_action": {"action_type": "view_result", "label": "查看"},
            "task": {"task_id": task_id, "status": "completed"},
            "result": {
                "result_id": result_id or content_id,
                "content_id": content_id or None,
                "detail_url": detail_url or None,
            },
        },
        required=True,
    )  # type: ignore[return-value]


def decision_card(
    *,
    card_id: str,
    source_kind: str,
    title: str,
    body: str,
    options: list[dict[str, Any]],
) -> dict[str, Any]:
    return normalize_card(
        {
            "schema_version": CARD_SCHEMA_VERSION,
            "card_id": card_id,
            "card_kind": "decision",
            "source_kind": source_kind,
            "variant": "default",
            "title": title,
            "body": body,
            "options": options,
        },
        required=True,
    )  # type: ignore[return-value]


def info_card(
    *, card_id: str, source_kind: str, title: str, body: str
) -> dict[str, Any]:
    return normalize_card(
        {
            "schema_version": CARD_SCHEMA_VERSION,
            "card_id": card_id,
            "card_kind": "info",
            "source_kind": source_kind,
            "variant": "default",
            "title": title,
            "body": body,
            "primary_action": {"action_type": "acknowledge", "label": "知道了"},
        },
        required=True,
    )  # type: ignore[return-value]


def async_status_card(
    *,
    source_kind: str,
    title: str,
    task_id: str,
    status: str,
    body: str = "",
    progress_percent: int = 0,
    stage: str = "",
    external_task_id: str = "",
    result_id: str = "",
    content_id: str = "",
    detail_url: str = "",
    retryable: bool = True,
) -> dict[str, Any]:
    """将异步任务状态事件映射为标准化“进行中/失败任务卡片”或“已完成结果卡片”。

    仅当完成态事件明确携带有效的结果或内容引用(result_ref)时，才生成可点击查看的结果卡片；
    若引用缺失则降级为失败任务卡片，避免客户端收到无法跳转的死链按钮。
    """
    task_id = str(task_id or "").strip()
    result_ref = str(result_id or content_id or "").strip()
    normalized = str(status or "").strip()
    if normalized == "completed" and result_ref:
        return result_card(
            card_id=f"{source_kind}:result:{task_id}",
            source_kind=source_kind,
            title=title,
            body=body or "任务已完成，可查看结果。",
            task_id=task_id,
            result_id=result_ref,
            content_id=str(content_id or "").strip(),
            detail_url=detail_url,
        )
    task_status = "active"
    primary_type, primary_label = "view_progress", "查看具体过程"
    secondary_type, secondary_label = "", ""
    card_body = body
    if normalized in {"failed", "cancelled"} or (
        normalized == "completed" and not result_ref
    ):
        task_status = "cancelled" if normalized == "cancelled" else "failed"
        primary_type, primary_label = "retry", "重试"
        secondary_type, secondary_label = "dismiss", "关掉"
        if normalized == "completed" and not result_ref:
            card_body = card_body or "任务完成但缺少可查看的结果引用。"
            retryable = True
    elif normalized in {"requested", "accepted", "progress", "active", ""}:
        task_status = "active"
    return task_card(
        card_id=f"{source_kind}:task:{task_id}",
        source_kind=source_kind,
        title=title,
        body=card_body or "任务正在后台处理中。",
        task_id=task_id,
        status=task_status,
        progress_percent=progress_percent,
        stage=stage,
        external_task_id=external_task_id,
        retryable=bool(retryable),
        primary_action_type=primary_type,
        primary_label=primary_label,
        secondary_action_type=secondary_type,
        secondary_label=secondary_label,
    )


def _normalize_option(value: Any, index: int) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"card.options[{index}] must be a JSON object")
    option_id = str(value.get("option_id") or "").strip()
    label = str(value.get("label") or "").strip()
    action_type = str(value.get("action_type") or "select").strip()
    if not option_id or not label:
        raise ValueError(f"card.options[{index}] requires option_id and label")
    if action_type not in CARD_ACTION_TYPES:
        raise ValueError(f"unsupported card.options[{index}].action_type")
    option = {"option_id": option_id, "label": label, "action_type": action_type}
    send_text = str(value.get("send_text") or "").strip()
    if send_text:
        option["send_text"] = send_text
    return option


def _normalize_action(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"card.{field} must be a JSON object")
    action_type = str(value.get("action_type") or "").strip()
    label = str(value.get("label") or "").strip()
    if not action_type or not label:
        raise ValueError(f"card.{field} requires action_type and label")
    if action_type not in CARD_ACTION_TYPES:
        raise ValueError(f"unsupported card.{field}.action_type: {action_type}")
    action = {"action_type": action_type, "label": label}
    for key in ("card_id", "option_id", "task_id", "result_id"):
        text = str(value.get(key) or "").strip()
        if text:
            action[key] = text
    return action


def _normalize_task(value: dict[str, Any]) -> dict[str, Any]:
    task_id = str(value.get("task_id") or "").strip()
    if not task_id:
        raise ValueError("card.task.task_id is required")
    status = str(value.get("status") or "active").strip()
    if status not in {"active", "failed", "cancelled", "completed"}:
        raise ValueError(f"unsupported card.task.status: {status}")
    try:
        progress = max(0, min(100, int(float(value.get("progress_percent", 0)))))
    except (TypeError, ValueError):
        progress = 0
    return {
        "task_id": task_id,
        "external_task_id": str(value.get("external_task_id") or "").strip() or None,
        "status": status,
        "stage": str(value.get("stage") or "").strip(),
        "progress_percent": progress,
        "retryable": bool(value.get("retryable", False)),
    }


def _normalize_result(value: dict[str, Any]) -> dict[str, Any]:
    result_id = str(value.get("result_id") or "").strip()
    content_id = str(value.get("content_id") or "").strip()
    if not result_id and not content_id:
        raise ValueError("card.result requires result_id or content_id")
    return {
        "result_id": result_id or content_id,
        "content_id": content_id or None,
        "detail_url": str(value.get("detail_url") or "").strip() or None,
    }


__all__ = [
    "CARD_KINDS",
    "CARD_SCHEMA_VERSION",
    "CARD_VARIANTS",
    "async_status_card",
    "decision_card",
    "info_card",
    "normalize_card",
    "result_card",
    "task_card",
]
