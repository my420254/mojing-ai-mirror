"""
【ToolInvocationStore 工具调用追踪与审计协议 (Tool Invocation Tracing Protocol)】

================================================================================
【设计背景: 全链路可观测性 (Full Observability & APM)】
大模型在企业内部拥有越来越高的系统权限,它调用的每一个工具、传进去的每一个参数、
耗时多久、返回了什么结果、触发了什么异步任务,都必须受到严密审计:
1. 「溯源因果」: 某笔订单是谁退款的?是哪个模型版本调了哪个工具?
2. 「幂等去重」: 如果模型网络抖动,同一轮连发了两次相同的创建订单工具,
   InvocationRecord 记录的入参指纹能在毫秒级拦截重复执行,实现系统级防重!
3. 「异步追踪 (Trace Linkage)」: 将前台大模型的 `tool_call_id` 与后台异步微服务的
   `runtime_task_id` 以及分布式分布式追踪系统(如 SkyWalking / Jaeger)的 `trace_id` 全链路打通。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol

# 工具分类枚举:
# - "sync_read": 同步只读查询
# - "sync_write": 同步写操作
# - "async_task": 异步派发长任务
ToolCategory = Literal["sync_read", "sync_write", "async_task"]

# 工具调用审计流转状态枚举:
# - "requested": 模型已发出调用请求,已建档
# - "running": 工具正在本地执行中
# - "submitted": 异步任务已成功入队落盘(针对 durable 模式)
# - "succeeded": 工具执行成功
# - "failed": 执行异常报错
# - "blocked": 被风控策略或人工审批驳回拦截
# - "deduped": 命中防重缓存,已自动幂等去重跳过
ToolInvocationStatus = Literal[
    "requested",
    "running",
    "submitted",
    "succeeded",
    "failed",
    "blocked",
    "deduped",
]


@dataclass(slots=True)
class ToolInvocationRecord:
    """模型发起的工具调用起始审计主记录 (Tool Invocation Start Record)。

    【属性详解】:
        invocation_id (str): 本次调用的全局唯一追踪 ID。
        tenant_key (str): 租户隔离标识。
        session_key (str): 会话隔离标识。
        tool_call_id (str | None): 模型厂商生成的 tool_call_id。
        tool_name (str): 工具名称。
        tool_category (str): 分类("sync_read", "sync_write", "async_task")。
        execution_mode (str): 执行模式("inline" 或 "durable")。
        status (str): 当前生命周期状态。
        input_json (dict[str, Any] | None): 模型传入的结构化实参快照。
        runtime_task_id (str | None): 若触发了后台任务,记录任务 ID。
        business_ref_type (str | None): 关联业务实体类型(如 "order", "skin_report")。
        business_ref_id (str | None): 关联业务实体主键。
        trace_id (str | None): 全链路分布式 Trace ID。
        output_summary (str | None): 结果摘要。
        last_error (str | None): 异常报错。
        source_message_id (str | None): 引发该调用的原始消息 ID。
    """

    invocation_id: str
    tenant_key: str
    session_key: str
    tool_call_id: str | None
    tool_name: str
    tool_category: str
    execution_mode: str
    status: str
    input_json: dict[str, Any] | None = None
    runtime_task_id: str | None = None
    business_ref_type: str | None = None
    business_ref_id: str | None = None
    trace_id: str | None = None
    output_summary: str | None = None
    last_error: str | None = None
    source_message_id: str | None = None


@dataclass(slots=True)
class ToolInvocationCompletion:
    """工具执行完结时的回填补丁对象 (Invocation Completion Patch)。

    【属性详解】:
        status (str): 完结状态("succeeded", "failed", "submitted" 等)。
        output_summary (str | None): 输出结果单行摘要。
        runtime_task_id (str | None): 回填异步任务 ID。
        business_ref_type (str | None): 回填业务资产类型。
        business_ref_id (str | None): 回填业务资产 ID。
        trace_id (str | None): 分布式 Trace ID。
        last_error (str | None): 错误异常描述。
    """

    status: str
    output_summary: str | None = None
    runtime_task_id: str | None = None
    business_ref_type: str | None = None
    business_ref_id: str | None = None
    trace_id: str | None = None
    last_error: str | None = None


class ToolInvocationStore(Protocol):
    """工具调用链路审计存储协议契约 (Storage Protocol Contract)。"""

    async def record_started(self, record: ToolInvocationRecord) -> None:
        """记录工具调用的发起(入库持久化)。"""
        ...

    async def mark_completed(
        self,
        invocation_id: str,
        completion: ToolInvocationCompletion,
    ) -> None:
        """更新工具调用为终态(更新耗时、状态、输出摘要与错误)。"""
        ...
