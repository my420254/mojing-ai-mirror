"""
【会话轮次级副作用暂存与原子提交机制 (Staged Intent & Deferred Commit)】

================================================================================
【一、设计背景与大厂 SAGA / 2PC 思想】
在大模型流式对话场景中，智能体执行破坏性或写操作工具(例如：向用户手机发送短信、
发起一笔退款、写入真实订单数据库)面临极其严重的“幽灵写入(Ghost Mutation)”风险：
1. 风险场景：智能体在推理第 2 轮决定调用写操作工具，但当它在第 3 轮给用户解释时，
   用户突然发话打断(Barge-in / Interrupt)或者网络直接断开！
2. 严重后果：如果工具在调用的瞬间就物理写入数据库，那么即便轮次被打断，外部数据库已经被篡改，
   用户和智能体看到的状态产生不可逆的分裂与混乱。

【二、本模块的核心解决方案：延迟提交缓冲区 (SideEffectBuffer)】
1. 暂存意图 (stage)：在 ReAct 循环期间，写操作工具并不直接对外部世界产生不可逆影响，
   而是将意图及其提交函数 ('commit_fn') 和补偿回滚函数 ('rollback_fn') 暂存进缓冲区；
2. 轮次终态提交 (commit_all)：只有当整个单轮对话完整、无打断、流式输出彻底完成时，
   系统才整批原子执行 'commit_fn'；
3. 打断瞬时熔断回滚 (abort_all)：一旦捕获到用户打断信号或异常取消，无情丢弃暂存区并逆序执行
   'rollback_fn'，彻底杜绝半途写入造成的幽灵脏数据！
================================================================================
"""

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
    """一次副作用任务进入后台队列的执行结果回执。

    【属性详解】:
        ok (bool): 任务是否成功入队。
        task_type (str): 业务任务类型(如 "send_notification", "export_report")。
        stream (str): 目标队列流名称(如 "background_tasks")。
        queue_id (str | None): 消息队列分配的唯一作业 ID。
        error (str | None): 失败时的错误信息。
    """

    ok: bool
    task_type: str
    stream: str
    queue_id: str | None = None
    error: str | None = None


class PostTurnEffects:
    """轮次后置副作用调度抽象占位类。

    【设计考量】
    为子智能体 (SubagentBase) 提供统一的契约扩展插槽。
    当需要实现轻量级非阻塞副作用派发时，外部只需重写 'dispatch()' 并返回 'list[SubmittedTask]'。
    """

    async def dispatch(self, ctx: TurnContext) -> list[SubmittedTask]:
        """执行轮次后置派发(默认返回空列表)"""
        return []


# ---------------------------------------------------------------------------
# 企业级意图暂存与延迟提交(Staged Intent & Deferred Commit)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class StagedSideEffect:
    """暂存的外部物理副作用意图原子记录。

    【属性详解】:
        action_name (str): 动作名称(如 "delete_item", "send_sms")。
        payload (dict[str, Any]): 预绑定的业务参数载荷。
        commit_handler (Callable): 真正执行物理写操作的提交回调(支持同步或异步函数)。
        rollback_handler (Callable | None): 发生打断或异常时的反向补偿撤销回调(Saga 补偿动作)。
    """

    action_name: str
    payload: dict[str, Any]
    commit_handler: Callable[[dict[str, Any]], Awaitable[None] | None]
    rollback_handler: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None


class SideEffectBuffer:
    """会话轮次级副作用缓冲区(协程与上下文强隔离)。

    【工作机制】:
    - 整个生命周期与单次用户 Turn 严格绑定；
    - 在生成式对话(Generative Turn)未达到终态前，暂存写操作意图；
    - 只有当整个 Turn 正常结束，才调用 'commit_all()' 进行真实物理写；
    - 一旦检测到用户打断 (Barge-in)，立刻调用 'abort_all()' 逆序补偿销毁。
    """

    def __init__(self) -> None:
        """初始化缓冲区列表"""
        self._staged: list[StagedSideEffect] = []

    @property
    def staged_count(self) -> int:
        """获取当前暂存区未提交的副作用数量"""
        return len(self._staged)

    def stage(
        self,
        action: str,
        payload: dict[str, Any],
        commit_fn: Callable[[dict[str, Any]], Awaitable[None] | None],
        rollback_fn: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    ) -> None:
        """暂存一个写操作意图

        Args:
            action (str): 动作识别名。
            payload (dict[str, Any]): 预绑定的业务参数。
            commit_fn: 最终提交回调函数。
            rollback_fn: 打断时的补偿回滚函数(可选)。
        """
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
        """整轮对话正常结束，统一提交生效(顺序执行)"""
        if not self._staged:
            return
        logger.info("[SideEffect] 开始原子提交 {} 个副作用", len(self._staged))
        for item in self._staged:
            try:
                # 兼容处理同步或异步的 commit_handler
                res = item.commit_handler(item.payload)
                if inspect.isawaitable(res):
                    await res
                logger.info("[SideEffect] 副作用提交成功: action={}", item.action_name)
            except Exception as exc:
                # 记录提交故障日志，但保证后续其他副作用继续尝试推进
                logger.error(
                    "[SideEffect] 副作用提交失败: action={} err={}",
                    item.action_name,
                    exc,
                )
        # 提交完毕清空暂存区，防止二次提交
        self._staged.clear()

    async def abort_all(self) -> None:
        """遭遇打断(Barge-in)或异常取消，彻底销毁暂存，逆序执行回滚补偿，杜绝幽灵写入"""
        if not self._staged:
            return
        count = len(self._staged)
        logger.warning("[SideEffect] 捕获用户打断，销毁 {} 个未提交的暂存副作用", count)
        # 遵循工业级事务补偿规范：逆序(LIFO)执行回滚补偿动作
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
        # 彻底清空暂存区
        self._staged.clear()


__all__ = [
    "PostTurnEffects",
    "SideEffectBuffer",
    "StagedSideEffect",
    "SubmittedTask",
]
