from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from loguru import logger

if TYPE_CHECKING:
    from Mojing.harness.hooks import TurnContext


@dataclass
class SubmittedTask:

    ok: bool
    task_type: str
    stream: str
    queue_id: str | None = None
    error: str | None = None


class PostTurnEffects:

    async def dispatch(self, ctx: TurnContext) -> list[SubmittedTask]:
        return []




@dataclass(slots=True)
class StagedSideEffect:

    action_name: str
    payload: dict[str, Any]
    commit_handler: Callable[[dict[str, Any]], Awaitable[None] | None]
    rollback_handler: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None


class SideEffectBuffer:

    def __init__(self) -> None:
        self._staged: list[StagedSideEffect] = []

    @property
    def staged_count(self) -> int:
        return len(self._staged)

    def stage(
        self,
        action: str,
        payload: dict[str, Any],
        commit_fn: Callable[[dict[str, Any]], Awaitable[None] | None],
        rollback_fn: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    ) -> None:
        self._staged.append(
            StagedSideEffect(
                action_name=action,
                payload=payload,
                commit_handler=commit_fn,
                rollback_handler=rollback_fn,
            )
        )
        logger.info("[SideEffect] 副作用已暂存(未提交): action={}", action)

    async def commit_all(self) -> None:
        if not self._staged:
            return
        logger.info("[SideEffect] 开始原子提交 {} 个副作用", len(self._staged))
        for item in self._staged:
            try:
                res = item.commit_handler(item.payload)
                if inspect.isawaitable(res):
                    await res
                logger.info("[SideEffect] 副作用提交成功: action={}", item.action_name)
            except Exception as exc:
                logger.error(
                    "[SideEffect] 副作用提交失败: action={} err={}",
                    item.action_name,
                    exc,
                )
        self._staged.clear()

    async def abort_all(self) -> None:
        if not self._staged:
            return
        count = len(self._staged)
        logger.warning("[SideEffect] 捕获用户打断，销毁 {} 个未提交的暂存副作用", count)
        for item in reversed(self._staged):
            if item.rollback_handler:
                try:
                    res = item.rollback_handler(item.payload)
                    if inspect.isawaitable(res):
                        await res
                    logger.info(
                        "[SideEffect] 补偿动作执行完成: action={}", item.action_name
                    )
                except Exception as exc:
                    logger.error(
                        "[SideEffect] 补偿动作失败: action={} err={}",
                        item.action_name,
                        exc,
                    )
        self._staged.clear()


__all__ = [
    "PostTurnEffects",
    "SideEffectBuffer",
    "StagedSideEffect",
    "SubmittedTask",
]
