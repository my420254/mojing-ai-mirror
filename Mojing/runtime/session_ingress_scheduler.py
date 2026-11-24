"""
【会话单轮消费调度器 (Session Turn Scheduler)】

================================================================================
【一、模块定位与设计哲学】
'SessionTurnScheduler' 是整个会话输入管道的“消费引擎”。
它负责持续清空(drain)会话入口队列中的消息，并将它们以安全、有序的方式派发给真实的
智能体推理循环('TurnRunner' / 'ReactLoop')。

【二、四大核心工业级调度铁律】
1. 单会话强串行(Single Consumer per Session)：
   - 同一个 'session_key' 拥有唯一对应的作用域排他锁 ('drain_locks.hold(f"session_ingress:{session_key}")')；
   - 彻底避免同一个用户会话内同时跑两个大模型生成协程，导致对话历史交叉污染。
2. 绝对用户特权(User Message Absolute Priority)：
   - 用户真实输入优先于任何系统主动提醒(由底层的加权排序保证)。
3. 忙碌不抢占(No Preemption while Busy)：
   - 如果会话此刻正在忙碌生成中('is_busy' 为 True)，低优先级尽力而为(best_effort)
     的系统消息在入队时就会被准入钩子主动丢弃，绝不打断用户当前的会话心流。
4. 智能防抖与去重作废(Superseded & Expiration Cleaning)：
   - 消费前动态检测：若该消息已超时过期 ('is_expired')，标记 'expired' 放弃；
   - 若检测到队列里已经有了更新的同类意图(带有相同的 'dedupe_key')，旧消息标记 'superseded' 放弃；
   - 若检测到在这条系统通知后面，用户已经发了新的真实消息，系统通知主动标记 'dropped' 让路！
================================================================================
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from Mojing.runtime.scope_lock import ScopeLockRegistry
from Mojing.runtime.session_ingress_protocol import (
    SessionIngressDispatchResult,
    SessionIngressItem,
)
from Mojing.runtime.session_ingress_queue import SessionIngressQueue
from Mojing.runtime.session_turn_result import SessionTurnResult, SessionTurnResultStore

# 单轮执行回执状态到入口存储状态机更新方法的映射表
_TURN_RESULT_TO_INGRESS_MARKER = {
    "delivered": "mark_delivered",
    "dropped": "mark_dropped",
    "superseded": "mark_superseded",
    "expired": "mark_expired",
    "failed": "mark_failed",
}

# 单轮执行器函数类型：入参为 SessionIngressItem，执行一轮完整的智能体推理并返回结果回执
SessionTurnExecutor = Callable[
    [SessionIngressItem],
    Awaitable[SessionIngressDispatchResult | SessionTurnResult | None],
]

# 终态通知回调函数类型：当消息进入终态时通知外部订阅者(如 WebSocket 前端推送)
IngressTerminalCallback = Callable[[SessionIngressItem, str], Awaitable[None]]


class SessionTurnScheduler:
    """会话入口单轮调度消费引擎"""

    def __init__(
        self,
        ingress_queue: SessionIngressQueue,
        execute_turn: SessionTurnExecutor,
        *,
        drain_locks: ScopeLockRegistry | None = None,
        on_terminal: IngressTerminalCallback | None = None,
        result_store: SessionTurnResultStore | None = None,
    ) -> None:
        """初始化调度器

        Args:
            ingress_queue: 绑定的会话入口消息队列。
            execute_turn: 真正的单轮执行回调函数(驱动 ReActLoop)。
            drain_locks: 作用域锁注册表(保证单会话单消费者)。
            on_terminal: 达到终态时的外部通知回调。
            result_store: 执行结果因果回执存储库。
        """
        self._queue = ingress_queue
        self._execute_turn = execute_turn
        self._drain_locks = drain_locks or ScopeLockRegistry()
        self._on_terminal = on_terminal
        self._result_store = result_store
        # 记录当前正在占用大模型进行思考生成的会话集合
        self._busy_sessions: set[str] = set()
        self._busy_lock = asyncio.Lock()
        # 将准入丢弃逻辑挂载到队列的入队前置拦截钩子中
        self._queue.add_admission_hook(self.should_drop_on_enqueue)

    async def is_idle(self, session_key: str) -> bool:
        """检查指定会话当前是否处于空闲(无正在执行的轮次)状态"""
        async with self._busy_lock:
            return session_key not in self._busy_sessions

    async def is_busy(self, session_key: str) -> bool:
        """检查指定会话当前是否正在执行大模型推理生成"""
        return not await self.is_idle(session_key)

    async def should_drop_on_enqueue(self, item: SessionIngressItem) -> str | None:
        """入队前置拦截规则：尽力而为且要求忙碌让路的消息，若入队瞬间会话正忙，立刻丢弃！"""
        if item.delivery_policy != "best_effort":
            return None
        if item.preempt_policy not in {
            "drop_if_session_busy",
            "drop_if_session_busy_or_user_arrives",
        }:
            return None
        # 如果会话当前正忙，立刻给出丢弃原因，使其在入队瞬间直接进入 dropped 状态
        if await self.is_busy(item.session_key):
            return "best-effort ingress dropped because session was busy at submission"
        return None

    async def drain(self, session_key: str) -> int:
        """核心调度循环：排空并顺序消费指定会话的所有待处理消息

        【单会话串行保护机制】:
        使用 '_drain_locks.hold(f"session_ingress:{session_key}")'，确保在任何时刻，
        同一个 session_key 只有一个 'drain' 循环在执行，坚决杜绝多协程并发抢跑。

        Returns:
            int: 本次排空过程中成功递送并执行完毕的轮次数量 (delivered count)。
        """
        delivered = 0
        # 1. 抢占当前会话的专属消费锁
        async with self._drain_locks.hold(f"session_ingress:{session_key}"):
            while True:
                # 2. 如果会话正处于繁忙中，暂缓消费，等待当前运行轮次结束
                if await self.is_busy(session_key):
                    return delivered

                # 3. 原子认领队首排在第一位的合法消息(翻转为 dispatching 状态)
                item = await self._queue.claim_next_queued(
                    session_key,
                    summary="dispatching session turn",
                )
                # 队列已彻底排空，没有待处理消息，退出循环
                if item is None:
                    return delivered

                # 4.1 校验关卡 A：检查消息在等待期间是否已超时过期
                if item.is_expired():
                    await self._queue.store.mark_expired(
                        item.ingress_id,
                        summary="session ingress expired before dispatch",
                    )
                    await self._notify_terminal(item, "expired")
                    continue

                # 4.2 校验关卡 B：检查是否已被后续带有相同 dedupe_key 的更新消息覆盖作废
                if await self._is_superseded(item):
                    await self._queue.store.mark_superseded(
                        item.ingress_id,
                        summary="newer queued ingress with same dedupe_key exists",
                    )
                    await self._notify_terminal(item, "superseded")
                    continue

                # 4.3 校验关卡 C：检查是否有更新的真实用户消息到达，促使本条尽力而为通知主动让路
                if await self._is_preempted(item):
                    await self._queue.store.mark_dropped(
                        item.ingress_id,
                        summary="best-effort ingress dropped because a newer user message arrived",
                    )
                    await self._notify_terminal(item, "dropped")
                    continue

                # 5. 正式将当前会话标记为 Busy(繁忙占用状态)
                await self._set_busy(session_key, True)
                try:
                    # 6. 调用真正的智能体单轮执行函数(如运行 ReAct 推理)
                    result = await self._execute_turn(item)
                except Exception as exc:
                    # 7. 异常熔断自愈：捕获未预料异常，记录失败回执，确保会话不被死锁
                    error = str(exc) or exc.__class__.__name__
                    await self._save_result(
                        SessionTurnResult(
                            ingress_id=item.ingress_id,
                            status="failed",
                            error=error,
                        )
                    )
                    await self._queue.store.mark_failed(
                        item.ingress_id,
                        error,
                        summary="session turn execution failed",
                    )
                    await self._notify_terminal(item, "failed")
                else:
                    # 8.1 若返回的是结构化的 SessionTurnResult 回执
                    if isinstance(result, SessionTurnResult):
                        await self._save_result(result)
                        delivered_delta = await self._mark_from_turn_result(
                            item, result
                        )
                        delivered += delivered_delta
                        await self._notify_terminal(item, result.status)
                        continue

                    # 8.2 若返回的是 SessionIngressDispatchResult 或 None
                    outcome = result or SessionIngressDispatchResult.delivered()
                    if outcome.status == "dropped":
                        await self._save_result(
                            SessionTurnResult(
                                ingress_id=item.ingress_id,
                                status="dropped",
                            )
                        )
                        await self._queue.store.mark_dropped(
                            item.ingress_id,
                            summary=outcome.summary
                            or "session turn dropped by executor",
                        )
                        await self._notify_terminal(item, "dropped")
                    else:
                        await self._save_result(
                            SessionTurnResult(
                                ingress_id=item.ingress_id,
                                status="delivered",
                            )
                        )
                        await self._queue.store.mark_delivered(
                            item.ingress_id,
                            summary=outcome.summary or f"{item.turn_kind} delivered",
                        )
                        await self._notify_terminal(item, "delivered")
                        delivered += 1
                finally:
                    # 9. 无论执行成功与否，无条件释放会话的 Busy 状态，允许后续轮次继续推进
                    await self._set_busy(session_key, False)

    async def _is_superseded(self, item: SessionIngressItem) -> bool:
        """检查队列中是否存在更晚入队、且携带相同 dedupe_key 的新消息"""
        if item.dedupe_key is None:
            return False
        newer = await self._queue.store.find_newer_queued(
            session_key=item.session_key,
            dedupe_key=item.dedupe_key,
            after_created_at_ms=item.created_at_ms,
            exclude_ingress_id=item.ingress_id,
        )
        return newer is not None

    async def _is_preempted(self, item: SessionIngressItem) -> bool:
        """检查在当前系统消息入队后，是否已经有新的用户真实发言到达，触发让路抢占"""
        if item.delivery_policy != "best_effort":
            return False
        if item.preempt_policy not in {
            "drop_if_user_arrives",
            "drop_if_session_busy_or_user_arrives",
        }:
            return False
        newer_user_message = await self._queue.store.find_newer_user_message(
            session_key=item.session_key,
            after_created_at_ms=item.created_at_ms,
            exclude_ingress_id=item.ingress_id,
        )
        return newer_user_message is not None

    async def _set_busy(self, session_key: str, busy: bool) -> None:
        """原子切换会话繁忙状态集合"""
        async with self._busy_lock:
            if busy:
                self._busy_sessions.add(session_key)
            else:
                self._busy_sessions.discard(session_key)

    async def _notify_terminal(self, item: SessionIngressItem, status: str) -> None:
        """向外部通知回调派发终态变更事件"""
        if self._on_terminal is None:
            return
        await self._on_terminal(item, status)

    async def _save_result(self, result: SessionTurnResult) -> None:
        """持久化保存单轮执行回执"""
        if self._result_store is None:
            return
        await self._result_store.save(result)

    async def _mark_from_turn_result(
        self,
        item: SessionIngressItem,
        result: SessionTurnResult,
    ) -> int:
        """根据单轮执行回执中的状态，同步调用存储库对应的标记方法"""
        marker_name = _TURN_RESULT_TO_INGRESS_MARKER.get(result.status)
        if marker_name is None:
            await self._queue.store.mark_failed(
                item.ingress_id,
                f"unsupported session turn result status: {result.status}",
                summary="session turn execution failed",
            )
            return 0

        if result.status == "failed":
            await self._queue.store.mark_failed(
                item.ingress_id,
                result.error or "session turn failed",
                summary="session turn execution failed",
            )
            return 0

        # 反射调用对应的 mark_* 方法(如 mark_delivered)
        marker = getattr(self._queue.store, marker_name)
        await marker(
            item.ingress_id,
            summary=_turn_result_summary(item, result),
        )
        return 1 if result.status == "delivered" else 0


def _turn_result_summary(item: SessionIngressItem, result: SessionTurnResult) -> str:
    """生成回执简要说明"""
    if result.status == "delivered":
        return f"{item.turn_kind} delivered"
    return f"session turn {result.status}"
