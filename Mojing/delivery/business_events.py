"""将既有工具调用语义转换为 Go Backend 标准化业务事件的兼容适配层。

视觉展示样式字段刻意不跨过该传输边界；基于内容与上下文生成的确定性事件 ID
允许 SSE 实时通道与后台补推通道安全重放同一业务事件而实现消费幂等。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def business_event(card: dict[str, Any]) -> dict[str, Any]:
    kind = card["card_kind"]
    task = dict(card.get("task") or {})
    status = task.get("status", "active")
    event_type = {
        "info": "info.created",
        "decision": "decision.requested",
        "task": "task.status_changed",
        "result": "task.status_changed",
    }[kind]
    if (
        kind == "task"
        and status == "active"
        and not task.get("progress_percent")
        and not task.get("stage")
    ):
        event_type = "task.created"
    payload: dict[str, Any] = {
        "title": card["title"],
        "summary": card.get("body", ""),
    }
    if kind in {"task", "result"}:
        payload.update({k: v for k, v in task.items() if k != "task_id"})
        payload["status"] = "queued" if event_type == "task.created" else status
        if card.get("result"):
            payload["result"] = {
                k: v for k, v in card["result"].items() if k != "detail_url"
            }
    if kind == "decision":
        payload["options"] = card.get("options", [])
    event = {
        "schema_version": "1",
        "event_type": event_type,
        "source_kind": card["source_kind"],
        "entity_id": card["card_id"],
        "task_id": task.get("task_id", ""),
        "payload": payload,
    }
    digest = hashlib.sha256(
        json.dumps(event, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    event["event_id"] = "business:" + digest
    return event
