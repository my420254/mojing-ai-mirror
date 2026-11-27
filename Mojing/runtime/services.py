"""
【运行时底座核心门面服务 (Runtime Services Facade)】

================================================================================
【一、模块定位与设计哲学】
'RuntimeServices' 是整个智能体系统执行异步后台任务(Durable Tasks)的顶级统一门面。
它将任务的状态持久化存储 ('RuntimeTaskStore')、消息队列投递 ('TaskQueue') 与
租户计费度量 ('action_usage_store') 紧密编排在一起。

【二、经典工业级防孤儿任务设计(DB-First / Write-Ahead Pattern)】
在异步分布式系统中，最致命的隐患就是“孤儿任务与状态不一致”：
- 如果先入队列 (Enqueue)，再写数据库：
  一旦 Redis 入队成功，但数据库连接池耗尽导致写 DB 失败，Worker 从 Redis 消费到该任务时，
  在数据库中查不到记录，不知道属于哪个租户，任务直接变为黑盒孤儿！
- 本模块遵循标准的预写审计模式 (DB-First Pattern)：
  1. 第一步：先向数据库写入处于 'queued' 状态的任务记录('record_queued_required')；
  2. 第二步：将任务信封塞入消息队列(Redis / 内存队列)，拿到队列消息 ID；
  3. 第三步(异常自愈)：若第二步队列崩了，立刻回写数据库将该任务标记为 'failed'，绝不留下悬空脏数据；
  4. 第四步：若入队成功，把队列分配的 'queue_message_id' 回填到数据库记录，实现全链路双向绑定！
================================================================================
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from loguru import logger

from Mojing.runtime.task_protocol import TaskEnvelope
from Mojing.runtime.task_updater import RuntimeTaskUpdater

if TYPE_CHECKING:
    from Mojing.runtime.task_queue import InMemoryTaskQueue
    from Mojing.runtime.task_state import RuntimeTaskStore


class RuntimeServices:
    """运行时任务全生命周期调度门面服务"""

    def __init__(
        self,
        *,
        task_queue: InMemoryTaskQueue,
        task_state_store: RuntimeTaskStore | None = None,
        action_usage_store: object | None = None,
        outbox_task_types: tuple[str, ...] | set[str] | list[str] | None = None,
        outbox_fast_path: Callable[[str], Awaitable[Any]] | None = None,
        task_card_projector: Callable[[TaskEnvelope], Awaitable[Any]] | None = None,
    ) -> None:
        """初始化运行时底座服务

        Args:
            task_queue: 进程内异步消息队列(InMemoryTaskQueue，配合 PG agent_runtime_tasks 自愈)。
            task_state_store: 任务状态持久化数据库存储库(如 Postgres 仓库)。
            action_usage_store: 可选的租户动作计费与配额计量存储库。
            outbox_task_types: 走事务性发件箱的任务类型集合(不进入 Redis Stream)。
            outbox_fast_path: 可选的快速直发协程回调。
        """
        self._task_queue = task_queue
        self._task_state_store = task_state_store
        self._task_updater = RuntimeTaskUpdater(task_state_store)
        self._action_usage_store = action_usage_store
        self._outbox_task_types: set[str] = set(outbox_task_types or ())
        self._outbox_fast_path = outbox_fast_path
        self._task_card_projector = task_card_projector

    def set_task_card_projector(
        self, projector: Callable[[TaskEnvelope], Awaitable[Any]] | None
    ) -> None:
        """注册后台自发任务（obligation / skin_profile_sync）的聊天任务卡投影回调。"""
        self._task_card_projector = projector

    def set_outbox_handler(
        self,
        task_types: tuple[str, ...] | set[str] | list[str],
        fast_path: Callable[[str], Awaitable[Any]] | None = None,
    ) -> None:
        """配置发件箱任务类型与 Fast-Path 直发处理器"""
        self._outbox_task_types = set(task_types)
        self._outbox_fast_path = fast_path

    @property
    def task_state_store(self) -> RuntimeTaskStore | None:
        """获取底层任务状态数据库存储库"""
        return self._task_state_store

    @property
    def task_updater(self) -> RuntimeTaskUpdater:
        """获取任务状态更新驱动器"""
        return self._task_updater

    async def submit_task(
        self,
        task: TaskEnvelope,
        *,
        tool_name: str | None = None,
        summary: str | None = None,
    ) -> str:
        """核心方法：安全持久化并投递后台异步任务

        【执行管线】:
        1. 数据库预写排队记录 (queued)；
        2. 任务分流处理：
           - 跨服务外发任务(如 deep_research, image_analysis 等)：
             坚决不入 Redis Stream，生成 outbox 标记，异步触发 Fast-Path 抢占行锁直发 Kafka；
           - Agent 内部长耗时任务(如 memory_extract, postprocess, dream 等)：
             推入 Redis Stream 等待本集群各 Pod 的内部 Worker 竞争消费；
        3. 队列故障安全降级回滚 (mark_failed)；
        4. 关联消息 ID 回填；
        5. 租户配额计量累加。

        Args:
            task (TaskEnvelope): 打包好的任务标准信封(含 task_id、tenant_key、payload 等)。
            tool_name (str | None): 触发该任务的工具名称(如 "skin_analysis")。
            summary (str | None): 任务的可读初始描述摘要。

        Returns:
            str: 消息队列为该任务分配的消息唯一 ID (queue_message_id)。
        """
        if self._task_state_store is not None:
            try:
                await self._task_updater.record_queued_required(
                    task,
                    tool_name=tool_name,
                    summary=summary,
                )
            except Exception as exc:
                logger.error(
                    "RuntimeServices.record_queued failed before enqueue: task_id={} error={}",
                    task.task_id,
                    exc,
                )
                raise

        if (
            self._outbox_task_types
            and str(task.task_type or "") in self._outbox_task_types
        ):
            queue_message_id = f"outbox-{task.task_id}"
            if self._task_state_store is not None:
                await self._task_updater.attach_queue_message_id(task, queue_message_id)
            await self._record_action_submitted(task)
            await self._maybe_project_background_task_card(task)

            if self._outbox_fast_path is not None:
                try:
                    asyncio.create_task(self._outbox_fast_path(task.task_id))
                except Exception as exc:
                    logger.warning(
                        "submit_task: outbox fast-path trigger failed: {}", exc
                    )
            return queue_message_id

        try:
            queue_message_id = await self._task_queue.enqueue(task)
        except Exception as exc:
            if self._task_state_store is not None:
                await self._task_updater.mark_failed(
                    task,
                    f"enqueue failed: {exc}",
                    summary="runtime task enqueue failed",
                )
            raise

        if self._task_state_store is not None:
            await self._task_updater.attach_queue_message_id(task, queue_message_id)

        await self._record_action_submitted(task)
        return queue_message_id

    async def _maybe_project_background_task_card(self, task: TaskEnvelope) -> None:
        if self._task_card_projector is None:
            return
        payload = task.payload if isinstance(task.payload, dict) else {}
        source = str(payload.get("source") or "").strip()
        service_role = str(getattr(task, "service_role", "") or "").strip()
        if (
            service_role != "mojing:obligation-dispatch"
            and source not in {"obligation", "skin_profile_sync"}
        ):
            return
        if str(task.task_type or "") not in {"deep_research", "skin_diary_generation"}:
            return
        try:
            await self._task_card_projector(task)
        except Exception as exc:
            logger.warning(
                "submit_task: background task card projection failed task_id={}: {}",
                task.task_id,
                exc,
            )

    async def _record_action_submitted(self, task: TaskEnvelope) -> None:
        """记录动作提交配额度量(安全容错，非核心阻断链)"""
        store = self._action_usage_store
        if store is None:
            return
        tenant_key = str(
            task.tenant_key or task.payload.get("tenant_key") or ""
        ).strip()
        action_key = str(task.payload.get("action_key") or "").strip()
        if not tenant_key or not action_key:
            return
        try:
            await store.incr_submitted(tenant_key, action_key)
        except Exception as exc:
            logger.warning(
                "RuntimeServices.record_action_submitted failed: task_id={} tenant={} action={} err={}",
                task.task_id,
                tenant_key,
                action_key,
                exc,
            )
