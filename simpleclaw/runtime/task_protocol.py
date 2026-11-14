"""
【后台持久化任务通用协议 (Durable Task Protocol)】

================================================================================
【一、模块定位与设计哲学】
在生产级智能体运行时中，大语言模型执行的工具不能都是几百毫秒就跑完的本地函数。
经常会遇到极重度的异步作业：
- 例如：向第三方 AI 生成服务器请求渲染一张 4K 高清护肤对比图（耗时 15-40 秒）；
- 例如：从外部电商系统抓取全店 200 款产品的最新成分表并写入向量数据库（耗时 2 分钟）；
- 例如：调用医疗影像分析大模型执行病灶分割（耗时 30 秒）。

如果让智能体主循环一直卡死在那里等待 HTTP 响应：
1. 会话完全挂起，用户无法输入任何消息，体验极差；
2. 一旦云服务器重启、网络抖动或网关超时（Nginx 60s 超时），整个任务和生成上下文直接灰飞烟灭！

【二、异步持久化任务架构三要素】
本模块抽象了跨网络、跨进程传递的通用契约：
1. `TaskEnvelope` (任务信封)：携带参数、租户/会话、作用域锁（scope_key）、重试次数，被投递进持久化消息队列；
2. `RuntimeTaskRecord` (任务事实状态记录)：存放在关系型数据库中，作为对外的唯一可信事实源 (Single Source of Truth)；
3. `TaskExecutionResult` (执行结果标准收据)：后台独立 Worker 消费执行后返回给调度器的结构化回执；
4. `RuntimeEvidence` (物理凭据)：任务执行中产出的可验证证据（如生成的文件 ID、报表对象）。
================================================================================
"""

from __future__ import annotations

import json
import socket
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

# 框架保留的基础消息流（Stream）主题
BaseTaskStream = Literal["background", "dead-letter"]
BACKGROUND_STREAM: BaseTaskStream = "background"       # 默认通用后台执行流
DEAD_LETTER_STREAM: BaseTaskStream = "dead-letter"     # 多次重试依然失败进入的死信流
TaskStream = str

# 任务执行结果状态
TaskStatus = Literal["succeeded", "failed", "noop", "wait_external"]

# 任务事实状态机流转枚举
RuntimeTaskStatus = Literal[
    "queued",         # 已入队，等待后台 Worker 认领
    "running",        # Worker 正在执行中
    "wait_external",  # 已发起外部第三方系统调用，进入异步轮询或等待 Webhook 回调
    "succeeded",      # 成功完成并产出有效业务结果
    "failed",         # 执行发生严重异常失败
    "cancelled",      # 被用户或管理员手动取消
]


def _now_ms() -> int:
    """获取系统当前毫秒时间戳"""
    return int(time.time() * 1000)


def make_trace_id() -> str:
    """生成全局链路追踪 trace_id (UUID4 纯十六进制小写)"""
    return uuid.uuid4().hex


def make_consumer_name(role: str) -> str:
    """生成符合大厂分布式规范的消费者唯一实例名 (角色:主机名:短随机串)"""
    return f"{role}:{socket.gethostname()}:{uuid.uuid4().hex[:8]}"


@dataclass(slots=True)
class TaskEnvelope:
    """跨服务/跨队列传递的标准任务信封数据类

    【属性详解】:
        task_type (str): 业务任务类型识别名（如 "analyze_skin_image", "sync_knowledge_base"）。
        payload (dict[str, Any]): 任务执行所需的完整业务入参字典。
        stream (TaskStream): 目标投递的消息流/队列主题（如 "background"）。
        tenant_key (str | None): 租户隔离唯一标识。
        session_key (str | None): 关联的会话唯一标识。
        scope_key (str | None): 【细粒度保序键】同 scope_key 的任务在 Worker 内部串行互斥执行。
        trace_id (str): 全链路调用追踪 ID，穿透整个生命周期。
        task_id (str): 任务全局唯一编号（主键）。
        attempt (int): 当前已重试执行的次数（初次入队为 0）。
        max_attempts (int): 允许的最大重试上限次数（默认 3 次）。
        created_at_ms (int): 信封打包创建时间戳。
        service_role (str | None): 负责消费该任务的目标 Worker 服务角色名。
    """

    task_type: str
    payload: dict[str, Any]
    stream: TaskStream
    tenant_key: str | None = None
    session_key: str | None = None
    scope_key: str | None = None
    trace_id: str = field(default_factory=make_trace_id)
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    attempt: int = 0
    max_attempts: int = 3
    created_at_ms: int = field(default_factory=_now_ms)
    service_role: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """将信封转化为字典"""
        return asdict(self)

    def to_json(self) -> str:
        """将信封序列化为 JSON 字符串，供写入 Redis Streams 或 Kafka"""
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TaskEnvelope":
        """从字典反序列化重构成 TaskEnvelope 对象"""
        return cls(
            task_type=str(d["task_type"]),
            payload=dict(d.get("payload") or {}),
            stream=str(d["stream"]),
            tenant_key=d.get("tenant_key"),
            session_key=d.get("session_key"),
            scope_key=d.get("scope_key"),
            trace_id=str(d.get("trace_id") or make_trace_id()),
            task_id=str(d.get("task_id") or uuid.uuid4().hex),
            attempt=int(d.get("attempt") or 0),
            max_attempts=int(d.get("max_attempts") or 3),
            created_at_ms=int(d.get("created_at_ms") or _now_ms()),
            service_role=d.get("service_role"),
        )

    @classmethod
    def from_json(cls, s: str) -> "TaskEnvelope":
        """从 JSON 文本反序列化还原"""
        return cls.from_dict(json.loads(s))


@dataclass(slots=True)
class RuntimeEvidence:
    """任务执行推进或完成时产出的轻量物理证据 (Proof of Work)

    【设计背景】
    大模型声称“任务完成”必须有凭有据。Evidence 是系统沉淀的强事实摘要：
    记录了任务由谁生成、产生了哪个业务对象（business_ref_id）、以及结构化凭据载荷。
    """

    evidence_type: str                          # 证据类型（如 "image_processed", "invoice_created"）
    task_id: str | None = None                  # 归属的任务 ID
    trace_id: str | None = None                 # 链路追踪 ID
    tenant_key: str | None = None               # 租户隔离键
    session_key: str | None = None              # 会话隔离键
    business_ref_type: str | None = None        # 业务关联实体类型（如 "skin_report"）
    business_ref_id: str | None = None          # 业务关联实体唯一 ID
    summary: str | None = None                  # 可读简述
    payload: dict[str, Any] | None = None       # 附带的结构化指标凭据字典
    evidence_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at_ms: int = field(default_factory=_now_ms)

    def to_dict(self) -> dict[str, Any]:
        """序列化为字典"""
        return asdict(self)


@dataclass(slots=True)
class RuntimeTaskRecord:
    """数据库持久化的任务事实状态记录 (Durable Fact Record)

    【设计考量】
    存储在关系型数据库（如 Postgres）中，代表异步任务的权威事实视图。
    无论进程怎么挂、网络怎么断，都可以通过此记录对任务进行追踪、重试和健康巡检。
    """

    task_id: str                                # 任务唯一 ID（主键）
    task_type: str                              # 任务类型标识
    status: RuntimeTaskStatus                   # 当前状态机阶段
    tenant_key: str | None = None               # 归属租户
    session_key: str | None = None              # 归属会话
    trace_id: str | None = None                 # 全链路 trace_id
    tool_name: str | None = None                # 触发此任务的工具名
    queue_message_id: str | None = None         # 消息队列分配的消息序号（如 Redis Stream ID "173000-0"）
    external_job_id: str | None = None          # 第三方外部系统的异步作业 ID
    business_ref_type: str | None = None        # 业务产物类型
    business_ref_id: str | None = None          # 业务产物 ID
    summary: str | None = None                  # 进展或结果摘要
    error: str | None = None                     # 失败错误日志
    attempt: int = 1                            # 当前尝试重试次数
    max_attempts: int = 3                       # 允许的最大重试次数
    claimed_by: str | None = None               # 当前认领并执行该任务的 Pod 节点标识
    input_json: dict[str, Any] | None = None    # 任务初始入参
    output_json: dict[str, Any] | None = None   # 任务完成输出
    created_at_ms: int = field(default_factory=_now_ms)
    updated_at_ms: int = field(default_factory=_now_ms)

    @classmethod
    def from_envelope(
        cls,
        task: TaskEnvelope,
        *,
        status: RuntimeTaskStatus = "queued",
        tool_name: str | None = None,
        queue_message_id: str | None = None,
        summary: str | None = None,
    ) -> "RuntimeTaskRecord":
        """从 TaskEnvelope 镜像快速构建初始数据库记录"""
        now = _now_ms()
        return cls(
            task_id=task.task_id,
            task_type=task.task_type,
            status=status,
            tenant_key=task.tenant_key,
            session_key=task.session_key,
            trace_id=task.trace_id,
            tool_name=tool_name,
            queue_message_id=queue_message_id,
            summary=summary,
            attempt=int(task.attempt or 1),
            max_attempts=int(task.max_attempts or 3),
            claimed_by=None,
            input_json=dict(task.payload or {}),
            created_at_ms=task.created_at_ms or now,
            updated_at_ms=now,
        )

    def to_dict(self) -> dict[str, Any]:
        """转换为字典"""
        return asdict(self)


@dataclass(slots=True)
class TaskExecutionResult:
    """后台 Worker 执行完成某项作业后返回的结构化标准收据

    【四大核心终态】:
    - succeeded: 真实执行完成并产出了业务变更；
    - noop: 正常执行但未产生实质变更（如检查发现数据已是最新，无需修改）；
    - wait_external: 已成功触发外部系统，目前进入挂起等待外部回调或定时轮询阶段；
    - failed: 执行失败，Worker 框架据此判定是否需要进行指数退避重试或进死信队列。
    """

    status: TaskStatus                          # 状态枚举
    summary: str | None = None                  # 执行总结
    error: str | None = None                     # 异常信息
    details: dict[str, Any] | None = None       # 业务输出明细
    evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None  # 附带产出的凭据

    @classmethod
    def succeeded(
        cls,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> "TaskExecutionResult":
        """快捷工厂：任务成功完成"""
        return cls(status="succeeded", summary=summary, details=details, evidence=evidence)

    @classmethod
    def noop(
        cls,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> "TaskExecutionResult":
        """快捷工厂：空操作完成（无副作用）"""
        return cls(status="noop", summary=summary, details=details, evidence=evidence)

    @classmethod
    def triggered(
        cls,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> "TaskExecutionResult":
        """快捷工厂：已成功触发外部第三方系统"""
        return cls(status="wait_external", summary=summary, details=details, evidence=evidence)

    @classmethod
    def wait_external(
        cls,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> "TaskExecutionResult":
        """快捷工厂：等待外部系统回调"""
        return cls(status="wait_external", summary=summary, details=details, evidence=evidence)

    @classmethod
    def waiting_external(
        cls,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> "TaskExecutionResult":
        """快捷工厂：等待外部系统处理别名"""
        return cls(
            status="wait_external",
            summary=summary,
            details=details,
            evidence=evidence,
        )

    @classmethod
    def failed(
        cls,
        error: str,
        summary: str | None = None,
        *,
        details: dict[str, Any] | None = None,
        evidence: RuntimeEvidence | list[RuntimeEvidence] | None = None,
    ) -> "TaskExecutionResult":
        """快捷工厂：任务失败"""
        return cls(
            status="failed",
            summary=summary,
            error=error,
            details=details,
            evidence=evidence,
        )
