"""
【运行时任务状态更新门面 (Runtime Task Updater Facade)】

================================================================================
【一、模块定位与设计哲学】
'RuntimeTaskUpdater' 是所有 Worker 消费者、外部系统 Webhook 回调、事件监听器、轮询器的
“状态写入统一总线”。

【二、单一职责原则(Single Responsibility Principle)】
- Updater **不执行任何业务逻辑**；
- Updater **不决定下一步 workflow 走哪**；
- Updater 只干一件事：**将外部世界发生的物理事实(如排队、开始运行、等待外部、成功完成、失败抛错)，
  以兼容、安全、标准的方式写入底层的 'RuntimeTaskStore'**。

【三、高级动态反射兼容 (_compatible_kwargs)】
不同业务方对 'RuntimeTaskStore' 的实现可能存在参数版本演进(例如旧版本只有 'task' 参数，
新版本增加了 'claimed_by' 或 'evidence')。
Updater 内置了基于 'inspect.signature' 的动态参数适配器：
只将底层实现支持的关键字参数传递过去，自动过滤不支持的参数，极大提升了微服务跨版本升级时的向前兼容性。
================================================================================
"""

from __future__ import annotations

import inspect
from typing import Any

from loguru import logger

from Mojing.runtime.task_protocol import (
    RuntimeEvidence,
    RuntimeTaskRecord,
    TaskEnvelope,
    TaskExecutionResult,
)
from Mojing.runtime.task_state import RuntimeTaskStore


class RuntimeTaskUpdater:
    """围绕 RuntimeTaskStore 封装的薄状态更新门面类"""

    def __init__(self, store: RuntimeTaskStore | None = None) -> None:
        """初始化更新器，持有存储库引用(可为 None，支持懒加载注入)"""
        self._store = store

    @property
    def store(self) -> RuntimeTaskStore | None:
        """获取底层存储库实例"""
        return self._store

    def set_store(self, store: RuntimeTaskStore | None) -> None:
        """动态配置或热替换底层存储库"""
        self._store = store

    async def record_queued(
        self,
        task: TaskEnvelope,
        *,
        queue_message_id: str | None = None,
        tool_name: str | None = None,
        summary: str | None = None,
    ) -> RuntimeTaskRecord | None:
        """安全记录任务排队事实(非强制阻断，底层抛错仅打印警告)"""
        return await self._call_store(
            "record_queued",
            task,
            queue_message_id=queue_message_id,
            tool_name=tool_name,
            summary=summary,
        )

    async def attach_queue_message_id(
        self,
        task: TaskEnvelope | str,
        queue_message_id: str,
    ) -> RuntimeTaskRecord | None:
        """将消息队列生成的真实消息 ID(如 Redis entry id)关联回填到任务数据库中"""
        return await self._call_store(
            "attach_queue_message_id",
            task,
            queue_message_id,
        )

    async def record_queued_required(
        self,
        task: TaskEnvelope,
        *,
        queue_message_id: str | None = None,
        tool_name: str | None = None,
        summary: str | None = None,
    ) -> RuntimeTaskRecord | None:
        """【强保证预写】强制记录任务排队事实！若底层写 DB 失败，直接抛出异常阻断后续入队操作"""
        return await self._call_store_required(
            "record_queued",
            task,
            queue_message_id=queue_message_id,
            tool_name=tool_name,
            summary=summary,
        )

    async def mark_running(
        self,
        task: TaskEnvelope | str,
        *,
        claimed_by: str | None = None,
        summary: str | None = None,
    ) -> RuntimeTaskRecord | None:
        """标记任务已被 Worker 认领并开始运行 (running)"""
        return await self._call_store(
            "mark_running",
            task,
            claimed_by=claimed_by,
            summary=summary,
        )

    async def mark_wait_external(
        self,
        task: TaskEnvelope | str,
        *,
        external_job_id: str | None = None,
        summary: str | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> RuntimeTaskRecord | None:
        """标记任务已调用第三方系统，目前正在挂起等待外部处理 (wait_external)"""
        return await self._call_store(
            "mark_wait_external",
            task,
            external_job_id=external_job_id,
            summary=summary,
            evidence=evidence,
        )

    async def mark_waiting_external(
        self,
        task: TaskEnvelope | str,
        *,
        external_job_id: str | None = None,
        summary: str | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> RuntimeTaskRecord | None:
        """等待外部系统的语义别名"""
        return await self.mark_wait_external(
            task,
            external_job_id=external_job_id,
            summary=summary,
            evidence=evidence,
        )

    async def mark_succeeded(
        self,
        task: TaskEnvelope | str,
        *,
        summary: str | None = None,
        business_ref_type: str | None = None,
        business_ref_id: str | None = None,
        output_json: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> RuntimeTaskRecord | None:
        """标记任务成功完成 (succeeded)，并附着业务实体关联与交付凭据"""
        return await self._call_store(
            "mark_succeeded",
            task,
            summary=summary,
            business_ref_type=business_ref_type,
            business_ref_id=business_ref_id,
            output_json=output_json,
            evidence=evidence,
        )

    async def mark_failed(
        self,
        task: TaskEnvelope | str,
        error: str,
        *,
        claimed_by: str | None = None,
        summary: str | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> RuntimeTaskRecord | None:
        """标记任务执行失败 (failed)，并持久化错误日志"""
        return await self._call_store(
            "mark_failed",
            task,
            error,
            claimed_by=claimed_by,
            summary=summary,
            evidence=evidence,
        )

    async def mark_finished(
        self,
        task: TaskEnvelope,
        result: TaskExecutionResult,
    ) -> RuntimeTaskRecord | None:
        """根据标准收据 TaskExecutionResult 自动路由调用 mark_succeeded / mark_failed / mark_wait_external"""
        return await self._call_store("mark_finished", task, result)

    async def _call_store(
        self,
        method_name: str,
        *args: Any,
        **kwargs: Any,
    ) -> RuntimeTaskRecord | None:
        """安全调用底层存储库，自动过滤不兼容入参，异常时捕获报警并返回 None"""
        if self._store is None:
            return None
        method = getattr(self._store, method_name, None)
        if method is None:
            return None
        compatible_kwargs = _compatible_kwargs(method, kwargs)
        try:
            return await method(*args, **compatible_kwargs)
        except Exception as exc:
            logger.warning("RuntimeTaskUpdater.{} failed: {}", method_name, exc)
            return None

    async def _call_store_required(
        self,
        method_name: str,
        *args: Any,
        **kwargs: Any,
    ) -> RuntimeTaskRecord | None:
        """强制调用底层存储库，异常时直接向上抛出阻断"""
        if self._store is None:
            return None
        method = getattr(self._store, method_name, None)
        if method is None:
            raise AttributeError(f"RuntimeTaskStore missing {method_name}")
        compatible_kwargs = _compatible_kwargs(method, kwargs)
        return await method(*args, **compatible_kwargs)


def _compatible_kwargs(method: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """通过函数签名反射，自动筛选出目标方法能接收的有效关键字参数字典"""
    if not kwargs:
        return kwargs
    try:
        signature = inspect.signature(method)
    except (TypeError, ValueError):
        return kwargs
    # 若目标方法接收 **kwargs 可变字典，直接全量放行
    if any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        for param in signature.parameters.values()
    ):
        return kwargs
    allowed = {
        name
        for name, param in signature.parameters.items()
        if param.kind
        in {
            inspect.Parameter.KEYWORD_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        }
    }
    return {key: value for key, value in kwargs.items() if key in allowed}
