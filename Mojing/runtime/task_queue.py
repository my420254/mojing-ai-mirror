"""
【持久化异步任务队列抽象与驱动 (Task Queue Abstraction)】

================================================================================
【一、模块定位与设计哲学】
本模块是智能体异步执行生态的“物流传输带”。
它为系统提供统一的发布-订阅与消息消费抽象：
1. 'InMemoryTaskQueue': 单进程异步内存队列(基于 'asyncio.Queue')，专为极速本地开发、
   CI 自动化单测设计，启动无需任何外部中间件依赖；
2. 'RedisTaskQueue': 工业级分布式流式队列(基于 Redis Streams)：
   - 支持消费者组(Consumer Group)；
   - 支持阻塞拉取('xreadgroup' + 'block')；
   - 支持消息显式确认机制('xack')；
   - 【核心防死锁机制】集成自动死信重领认领机制('xautoclaim')：
     如果某个 Worker 进程执行到一半突然被 Kubernetes OOM 强杀或断电，它没来得及 ack 的消息
     会在闲置超过 'claim_min_idle_ms'(默认 60s)后，被其他存活的健康 Worker 自动抢回并重新执行，
     彻底杜绝分布式任务神秘丢失！
================================================================================
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from loguru import logger

from Mojing.runtime.task_protocol import TaskEnvelope, TaskStream


@dataclass(slots=True)
class TaskMessage:
    """从队列中拉取出来的包装消息数据类

    【属性详解】:
        stream (TaskStream): 来源队列流名称。
        queue_id (str): 队列中该消息的物理唯一 ID(如 Redis 的 "173000-0" 或内存的 "mem-1")。
        task (TaskEnvelope): 反序列化后的原始任务信封对象。
    """

    stream: TaskStream
    queue_id: str
    task: TaskEnvelope


class InMemoryTaskQueue:
    """单进程内存队列实现(仅用于本地单测与简易 Demo)"""

    def __init__(self) -> None:
        """初始化基于 stream 名分区的异步队列字典"""
        self._queues: dict[str, asyncio.Queue[TaskMessage]] = defaultdict(asyncio.Queue)
        self._counter = 0

    async def enqueue(self, task: TaskEnvelope) -> str:
        """将任务推入内存队列"""
        self._counter += 1
        queue_id = f"mem-{self._counter}"
        await self._queues[task.stream].put(
            TaskMessage(stream=task.stream, queue_id=queue_id, task=task)
        )
        return queue_id

    async def consume(
        self,
        stream: TaskStream,
        *,
        consumer_group: str,
        consumer_name: str,
        count: int = 1,
    ) -> list[TaskMessage]:
        """从内存队列消费消息(阻塞等待至少一条到达，随后非阻塞捞取剩余)"""
        del consumer_group, consumer_name
        queue = self._queues[stream]
        first = await queue.get()  # 阻塞等待首条消息
        items = [first]
        while len(items) < count and not queue.empty():
            items.append(queue.get_nowait())
        return items

    async def ack(self, message: TaskMessage, *, consumer_group: str) -> None:
        """确认消费(内存队列在 get 时已移出，无需任何物理 ACK)"""
        del message, consumer_group


class RedisTaskQueue:
    """基于 Redis Streams 的生产级持久化任务队列

    【生产级高可用设计】:
    - 采用 Redis Streams 作为存储介质，消息落盘于 Redis AOF/RDB；
    - 自动创建并维护消费者组 ('xgroup_create(mkstream=True)')；
    - 自动认领超时未确认的僵尸消息 ('xautoclaim')，实现节点崩溃自愈。
    """

    def __init__(
        self,
        *,
        url: str,
        stream_prefix: str = "simpleclaw:tasks",
        block_ms: int = 5000,
        batch_size: int = 8,
        claim_min_idle_ms: int = 60_000,
        maxlen: int | None = None,
    ) -> None:
        """初始化 Redis 队列连接参数

        Args:
            url (str): Redis 连接串(如 "redis://127.0.0.1:6379/0")。
            stream_prefix (str): 队列主题前缀命名空间(隔离不同业务系统)。
            block_ms (int): 长轮询阻塞超时毫秒数(默认 5000ms)。
            batch_size (int): 单次批量拉取的最大消息条数(默认 8 条)。
            claim_min_idle_ms (int): 判定工作节点死亡并将消息自动抢回的最小闲置毫秒数(默认 60000ms)。
            maxlen (int | None): Stream 裁剪上限(默认 10000 条，配合 approximate=True 限制内存增长)。
        """
        self._url = url
        self._stream_prefix = stream_prefix.rstrip(":")
        self._block_ms = max(100, block_ms)
        self._batch_size = max(1, batch_size)
        self._claim_min_idle_ms = max(0, int(claim_min_idle_ms or 0))
        self._maxlen = maxlen
        # 动态计算 socket 超时保护时间，必须大于 block_ms，防止长轮询被底层驱动误杀
        self._socket_timeout_s = max(self._block_ms / 1000.0 + 5.0, 10.0)
        self._socket_connect_timeout_s = 5.0
        self._client = None

    async def _get_client(self):
        """懒加载初始化异步 Redis 连接客户端 (aioredis)"""
        if self._client is not None:
            return self._client
        try:
            from redis import asyncio as aioredis
        except ImportError as exc:
            raise RuntimeError(
                "Redis 支持需要安装 redis 包：pip install 'redis[asyncio]'"
            ) from exc
        self._client = aioredis.from_url(
            self._url,
            decode_responses=True,
            socket_timeout=self._socket_timeout_s,
            socket_connect_timeout=self._socket_connect_timeout_s,
            retry_on_timeout=True,
        )
        return self._client

    def _stream_name(self, stream: TaskStream) -> str:
        """拼接带有前缀的完整 Redis Stream Key"""
        return f"{self._stream_prefix}:{stream}"

    async def _ensure_group(self, stream: TaskStream, consumer_group: str) -> None:
        """幂等保证目标消费者组存在(若不存在则自动以 mkstream=True 创建)"""
        client = await self._get_client()
        try:
            await client.xgroup_create(
                name=self._stream_name(stream),
                groupname=consumer_group,
                id="0",
                mkstream=True,
            )
        except Exception as exc:
            # 捕获 BUSYGROUP 说明别的节点已经创建好该组，属于良性并发，忽略即可
            if "BUSYGROUP" not in str(exc):
                raise

    async def enqueue(self, task: TaskEnvelope) -> str:
        """向 Redis Stream 投递任务信封

        Args:
            task (TaskEnvelope): 待投递的任务信封。

        Returns:
            str: Redis 生成的 Stream Entry ID(如 "1730000000000-0")。
        """
        client = await self._get_client()
        # 调用 XADD 写入，payload 存放 JSON 序列化字符串，maxlen 近似裁剪防无界膨胀
        kwargs: dict[str, Any] = {}
        if self._maxlen and self._maxlen > 0:
            kwargs["maxlen"] = self._maxlen
            kwargs["approximate"] = True
        msg_id = await client.xadd(
            self._stream_name(task.stream),
            {"payload": task.to_json()},
            **kwargs,
        )
        logger.debug(
            "task_queue.enqueue: stream={} type={} task_id={} redis_id={}",
            task.stream,
            task.task_type,
            task.task_id,
            msg_id,
        )
        return msg_id

    async def consume(
        self,
        stream: TaskStream,
        *,
        consumer_group: str,
        consumer_name: str,
        count: int = 1,
    ) -> list[TaskMessage]:
        """从消费者组中消费任务(带故障自愈与长轮询)

        【执行步骤】:
        1. 确保消费者组存在；
        2. 先尝试通过 'xautoclaim' 检查是否有其他僵尸 Worker 超时挂掉遗留的消息，优先抢回自愈；
        3. 若没有抢到僵尸消息，执行正常的 'xreadgroup(streams={stream: ">"})' 获取新消息。
        """
        await self._ensure_group(stream, consumer_group)
        client = await self._get_client()
        batch_count = max(1, min(count, self._batch_size))

        # 1. 优先尝试抢占超时未确认的孤儿消息
        reclaimed = await self._consume_stale_pending(
            stream,
            consumer_group=consumer_group,
            consumer_name=consumer_name,
            count=batch_count,
        )
        if reclaimed:
            return reclaimed

        # 2. 正常长轮询消费全新到达的消息(id=">")
        raw = await client.xreadgroup(
            groupname=consumer_group,
            consumername=consumer_name,
            streams={self._stream_name(stream): ">"},
            count=batch_count,
            block=self._block_ms,
        )
        if not raw:
            return []

        # 3. 反序列化
        items: list[TaskMessage] = []
        for _stream_name, entries in raw:
            items.extend(
                await self._deserialize_entries(client, stream, consumer_group, entries)
            )
        return items

    async def _consume_stale_pending(
        self,
        stream: TaskStream,
        *,
        consumer_group: str,
        consumer_name: str,
        count: int,
    ) -> list[TaskMessage]:
        """使用 Redis XAUTOCLAIM 指令自动抢占并转移闲置超时的死信消息所有权"""
        if self._claim_min_idle_ms <= 0:
            return []

        client = await self._get_client()
        try:
            # 自动将闲置超过 min_idle_time 的消息重新分配给当前 consumer
            raw = await client.xautoclaim(
                name=self._stream_name(stream),
                groupname=consumer_group,
                consumername=consumer_name,
                min_idle_time=self._claim_min_idle_ms,
                start_id="0-0",
                count=count,
            )
        except Exception as exc:
            logger.warning("task_queue.autoclaim failed: stream={} err={}", stream, exc)
            return []

        entries = _extract_xautoclaim_entries(raw)
        if not entries:
            return []

        items = await self._deserialize_entries(client, stream, consumer_group, entries)
        logger.info(
            "task_queue.autoclaim: stream={} consumer={} claimed={}",
            stream,
            consumer_name,
            len(items),
        )
        return items

    async def _deserialize_entries(
        self,
        client,
        stream: TaskStream,
        consumer_group: str,
        entries: list[tuple[str, dict[str, str]]],
    ) -> list[TaskMessage]:
        """安全反序列化 Redis Stream 条目，遇到脏数据自动告警跳过并 XACK，防止毒丸在 PEL 中死循环"""
        items: list[TaskMessage] = []
        for queue_id, fields in entries:
            payload = fields.get("payload")
            if not payload:
                logger.warning(
                    "task_queue.consume: empty payload, acking poison pill queue_id={}",
                    queue_id,
                )
                try:
                    await client.xack(
                        self._stream_name(stream), consumer_group, queue_id
                    )
                except Exception as ack_err:
                    logger.warning(
                        "task_queue.consume: failed to ack empty payload: {}", ack_err
                    )
                continue
            try:
                task = TaskEnvelope.from_json(payload)
            except Exception as exc:
                logger.error(
                    "task_queue.consume: deserialize failed for queue_id={}, acking poison pill: {}",
                    queue_id,
                    exc,
                )
                try:
                    await client.xack(
                        self._stream_name(stream), consumer_group, queue_id
                    )
                except Exception as ack_err:
                    logger.warning(
                        "task_queue.consume: failed to ack poison pill: {}", ack_err
                    )
                continue
            items.append(TaskMessage(stream=stream, queue_id=queue_id, task=task))
        return items

    async def ack(self, message: TaskMessage, *, consumer_group: str) -> None:
        """任务执行完毕确认 (XACK)，通知 Redis 从 Pending Entries List (PEL) 中移除"""
        client = await self._get_client()
        await client.xack(
            self._stream_name(message.stream),
            consumer_group,
            message.queue_id,
        )


def _extract_xautoclaim_entries(raw) -> list[tuple[str, dict[str, str]]]:
    """兼容不同版本 redis-py 对 XAUTOCLAIM 返回格式的差异提取条目"""
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        if len(raw) >= 2 and isinstance(raw[1], list):
            return raw[1]
        if raw and isinstance(raw[0], tuple) and len(raw[0]) == 2:
            return list(raw)
    return []
