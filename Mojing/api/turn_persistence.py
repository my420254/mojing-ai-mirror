"""用户回合持久化提交与被打断时的内存快照回滚辅助函数。"""

from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger

from Mojing.api.turn_streaming import _publish_hardware_dialogue_changed


def _restore_loop_snapshot(
    loop: Any,
    messages: list[Any],
    history_offset: int,
    consolidated_from: int,
) -> None:
    """清除被打断的废弃回合在内存消息历史中产生的一切增量变更。"""
    loop.messages = list(messages)
    loop.history_offset = history_offset
    loop.consolidated_from = consolidated_from


async def _finalize_hardware_turn(
    c: Any,
    *,
    chunk_batcher: Any | None,
    session_key: str,
    tenant_key: str,
    messages_before: int,
    capabilities: Any,
    device_id: str = "",
    device_code: str = "",
    message_id: str = "",
    ingress_id: str = "",
    owner_user_id: str = "",
    binding_id: str = "",
) -> bool:
    """先将回合结果持久化落盘，再向实时推送客户端发送流式终态(final)通知，确保读写一致。"""
    turn_saved = False
    try:
        turn_saved = bool(
            await asyncio.shield(
                c.sessions.save_turn(
                    session_key,
                    tenant_key,
                    messages_before,
                    owner_user_id=owner_user_id or None,
                    binding_id=binding_id or None,
                )
            )
        )
        if not turn_saved:
            logger.warning(
                "save_turn verification failed: tenant={} session={} messages_before={}",
                tenant_key,
                session_key,
                messages_before,
            )
    except Exception as e:
        logger.warning("save_turn 失败：{}", e)

    if chunk_batcher is not None:
        chunk_batcher.flush(final=True, persisted=turn_saved)
    if (
        turn_saved
        and capabilities.device_enabled
        and capabilities.prompt_surface == "device"
    ):
        await _publish_hardware_dialogue_changed(
            c,
            user_id=tenant_key,
            session_id=session_key,
            device_id=device_id,
            device_code=device_code,
            message_id=message_id,
            ingress_id=ingress_id,
            owner_user_id=owner_user_id,
            binding_id=binding_id,
        )
    return turn_saved
