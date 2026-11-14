"""
【SimpleClaw 运行时底座核心模块 (Runtime Core Substrate)】

================================================================================
【一、模块定位与系统全貌】
`simpleclaw.runtime` 是整个智能体操作系统的“内核底座（Kernel Substrate）”。
如果把 `ReActLoop` 比作 CPU 的单次运算指令，把 `Tools` 比作外部 I/O 设备，
那么 `Runtime` 模块就是负责多进程调度、并发控制、后台异步作业队列、会话排队与系统主动唤醒的操作系统内核。

本模块划分为四大核心支柱体系：
1. 会话入口与防抖调度流水线 (Session Ingress & Scheduling):
   - `SessionIngressQueue` / `SessionTurnScheduler`: 彻底解决用户连续打字（如 1 秒发 3 条消息）
     导致的会话并发竞争（Race Condition）与打断抢占（Preemption）。
2. 持久化异步后台任务体系 (Durable Tasks & Asynchronous Workers):
   - `TaskEnvelope` / `TaskQueue` / `RuntimeTaskStore`: 承载长耗时重度任务（如 30 秒的医学图像分析、
     长文档爬取与知识库切片）。通过 Redis 或内存队列异步投递，让主对话线程毫秒级响应。
3. 任务完工主动通知与主动激活体系 (Runtime Completion & System Activation):
   - `RuntimeCompletionRouter` / `SystemActivationRequest`: 当后台任务处理完毕，智能体如何主动
     敲门给用户发通知？如何根据会话空闲/忙碌状态智能决定是“弹窗通知”还是“注入下一轮注意力”？
4. 强类型通信协议项 (Runtime Input & Content Protocol):
   - `RuntimeMessageItem` / `RuntimeFunctionCallItem` / `RuntimeFunctionOutputItem`:
     抹平各厂商 API 差异的通用数据通信原语。
================================================================================
"""

from simpleclaw.runtime.attention import RuntimeTaskAttentionProvider
from simpleclaw.runtime.completion import (
    DefaultRuntimeCompletionRenderer,
    DefaultRuntimeCompletionRoutePolicy,
    InMemoryRuntimeCompletionEventStore,
    RuntimeCompletionActivationTerminalHandler,
    RuntimeCompletionAttentionProvider,
    RuntimeCompletionConsumeStatus,
    RuntimeCompletionDeliveryPolicy,
    RuntimeCompletionEvent,
    RuntimeCompletionEventStore,
    RuntimeCompletionRenderer,
    RuntimeCompletionRouteDecision,
    RuntimeCompletionRouteDecisionAction,
    RuntimeCompletionRoutePolicy,
    RuntimeCompletionRouteResult,
    RuntimeCompletionRouter,
    RuntimeCompletionStatus,
    SessionStateReader,
    SystemActivationSink,
    make_completion_event_id,
)
from simpleclaw.runtime.session_ingress_protocol import (
    SessionIngressDeliveryPolicy,
    SessionIngressDispatchResult,
    SessionIngressItem,
    SessionIngressMessageType,
    SessionIngressPreemptPolicy,
    SessionIngressPriority,
    SessionIngressStatus,
    SessionIngressTurnKind,
)
from simpleclaw.runtime.session_ingress_queue import SessionIngressQueue
from simpleclaw.runtime.session_ingress_scheduler import (
    IngressTerminalCallback,
    SessionTurnExecutor,
    SessionTurnScheduler,
)
from simpleclaw.runtime.session_ingress_state import (
    InMemorySessionIngressStore,
    SessionIngressStore,
)
from simpleclaw.runtime.services import RuntimeServices
from simpleclaw.runtime.system_activation import (
    SystemActivationRequest,
    SystemActivationSourceType,
)
from simpleclaw.runtime.task_protocol import (
    BACKGROUND_STREAM,
    DEAD_LETTER_STREAM,
    RuntimeEvidence,
    RuntimeTaskRecord,
    RuntimeTaskStatus,
    TaskEnvelope,
    TaskExecutionResult,
)
from simpleclaw.runtime.task_queue import InMemoryTaskQueue, RedisTaskQueue, TaskMessage
from simpleclaw.runtime.task_state import (
    InMemoryRuntimeTaskStore,
    RuntimeTaskStore,
    TaskStateStore,
)
from simpleclaw.runtime.task_updater import RuntimeTaskUpdater

__all__ = [
    # 消息流与死信队列主题常数
    "BACKGROUND_STREAM",
    "DEAD_LETTER_STREAM",
    # 任务完工事件渲染与路由
    "DefaultRuntimeCompletionRenderer",
    "DefaultRuntimeCompletionRoutePolicy",
    "InMemorySessionIngressStore",
    "IngressTerminalCallback",
    "InMemoryRuntimeTaskStore",
    "InMemoryRuntimeCompletionEventStore",
    "InMemoryTaskQueue",
    "RedisTaskQueue",
    # 任务凭据与运行时全局服务
    "RuntimeEvidence",
    "RuntimeServices",
    # 任务完工通知与路由组件
    "RuntimeCompletionAttentionProvider",
    "RuntimeCompletionActivationTerminalHandler",
    "RuntimeCompletionConsumeStatus",
    "RuntimeCompletionDeliveryPolicy",
    "RuntimeCompletionEvent",
    "RuntimeCompletionEventStore",
    "RuntimeCompletionRenderer",
    "RuntimeCompletionRouteDecision",
    "RuntimeCompletionRouteDecisionAction",
    "RuntimeCompletionRoutePolicy",
    "RuntimeCompletionRouteResult",
    "RuntimeCompletionRouter",
    "RuntimeCompletionStatus",
    # 后台异步任务管理与状态存储
    "RuntimeTaskAttentionProvider",
    "RuntimeTaskRecord",
    "RuntimeTaskStatus",
    "RuntimeTaskStore",
    "RuntimeTaskUpdater",
    # 会话入口队列与防抖调度
    "SessionIngressDispatchResult",
    "SessionIngressDeliveryPolicy",
    "SessionIngressItem",
    "SessionIngressMessageType",
    "SessionIngressPreemptPolicy",
    "SessionIngressPriority",
    "SessionIngressQueue",
    "SessionIngressStatus",
    "SessionIngressStore",
    "SessionIngressTurnKind",
    "SessionTurnExecutor",
    "SessionTurnScheduler",
    "SessionStateReader",
    # 系统主动触发与事件接收池
    "SystemActivationRequest",
    "SystemActivationSink",
    "SystemActivationSourceType",
    # 任务信封与结果协议
    "TaskEnvelope",
    "TaskExecutionResult",
    "TaskMessage",
    "TaskStateStore",
    "make_completion_event_id",
]
