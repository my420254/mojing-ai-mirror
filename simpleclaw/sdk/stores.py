"""
【RuntimeStoreBundle SDK 依赖存储打包容器 (SDK Store Dependencies Bundle)】

================================================================================
【设计背景: 控制反转与依赖注入 (IoC & DI)】
Agent 运行时依赖大量的存储介质与消息队列:
- 任务队列 (Task Queue): 用于投递和消费长耗时异步任务;
- 会话历史存储 (Session History Store): 用于持久化保存多轮问答的消息记录;
- 准入队列 (Session Ingress Store): 用于排队并发输入的用户请求;
- 人工审批流存储 (Tool Approval Store): 用于敏感高危工具的人工确认流程;
- 任务治理存储 (WorkItem Store): 用于维护复杂长任务与 Checklist 清单。

如果在每个组件内部都各自去读环境变量或建立 DB 连接,会导致系统极难维护且无法进行单元测试。
`RuntimeStoreBundle` 充当了整个运行时的「统一依赖注入清单 (Dependency Injection Container)」:
1. 生产环境: 传入连向 Redis、PostgreSQL、Kafka 的持久化 Store 实现;
2. 测试/本地开发: 一键调用 `RuntimeStoreBundle.in_memory()` 获取全套进程内测试存储,零配置秒级启动!
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from simpleclaw.runtime.completion import InMemoryRuntimeCompletionEventStore
from simpleclaw.runtime.session_ingress_state import InMemorySessionIngressStore
from simpleclaw.runtime.task_queue import InMemoryTaskQueue
from simpleclaw.runtime.task_state import InMemoryRuntimeTaskStore
from simpleclaw.sdk.history import InMemorySessionHistoryStore
from simpleclaw.runtime.session_turn_result import InMemorySessionTurnResultStore
from simpleclaw.subagent.store import InMemorySubagentRunStore
from simpleclaw.harness.approval import InMemoryToolApprovalStore
from simpleclaw.tools.state import InMemoryToolStateStore
from simpleclaw.workitem.store import InMemoryWorkItemStore

if TYPE_CHECKING:
    from simpleclaw.runtime.completion import RuntimeCompletionEventStore
    from simpleclaw.runtime.session_ingress_state import SessionIngressStore
    from simpleclaw.runtime.task_queue import RedisTaskQueue
    from simpleclaw.runtime.task_state import RuntimeTaskStore
    from simpleclaw.runtime.session_turn_result import SessionTurnResultStore
    from simpleclaw.sdk.history import SessionHistoryStore
    from simpleclaw.subagent.store import SubagentRunStore
    from simpleclaw.harness.approval import ToolApprovalStore
    from simpleclaw.tools.invocation import ToolInvocationStore
    from simpleclaw.tools.state import ToolStateStore
    from simpleclaw.workitem.store import WorkItemStore


@dataclass(slots=True)
class RuntimeStoreBundle:
    """SDK 层面的存储库与队列依赖聚合包。

    【参数详解】:
        task_queue (InMemoryTaskQueue | RedisTaskQueue):
            【作用】后台异步任务分发与拉取队列(内存队列或 Redis 队列)。
        task_state_store (RuntimeTaskStore | None):
            【作用】任务状态机持久化存储(记录任务 queued/running/succeeded 状态)。
        session_ingress_store (SessionIngressStore | None):
            【作用】会话入口消息存储(用于前台排队防并发穿透)。
        session_history_store (SessionHistoryStore | None):
            【作用】对话多轮历史消息存储库。
        session_turn_result_store (SessionTurnResultStore | None):
            【作用】每一轮对话最终执行结果(输出文本、Token用量、耗时)记录存储库。
        completion_event_store (RuntimeCompletionEventStore | None):
            【作用】异步后台任务完成事件存储库,供 AttentionProvider 监听。
        subagent_run_store (SubagentRunStore | None):
            【作用】子智能体派发与运行状态审计存储库。
        invocation_store (ToolInvocationStore | None):
            【作用】工具调用日志流水与幂等去重存储库。
        tool_state_store (ToolStateStore | None):
            【作用】动态工具暴露状态(ToolExposureState)持久化存储库。
        tool_approval_store (ToolApprovalStore | None):
            【作用】敏感高危工具的人机协同审批流(Human-in-the-Loop)状态存储库。
        work_item_store (WorkItemStore | None):
            【作用】WorkItem 任务治理、Checklist 清单与客观证据存储库。
        action_usage_store (object | None):
            【作用】租户高危业务操作用量计数与配额限制存储库。
    """

    task_queue: "InMemoryTaskQueue | RedisTaskQueue"
    task_state_store: "RuntimeTaskStore | None" = None
    session_ingress_store: "SessionIngressStore | None" = None
    session_history_store: "SessionHistoryStore | None" = None
    session_turn_result_store: "SessionTurnResultStore | None" = None
    completion_event_store: "RuntimeCompletionEventStore | None" = None
    subagent_run_store: "SubagentRunStore | None" = None
    invocation_store: "ToolInvocationStore | None" = None
    tool_state_store: "ToolStateStore | None" = None
    tool_approval_store: "ToolApprovalStore | None" = None
    work_item_store: "WorkItemStore | None" = None
    action_usage_store: object | None = None

    @classmethod
    def in_memory(cls) -> "RuntimeStoreBundle":
        """工厂方法: 一键装配全套进程内测试存储依赖 (开箱即用,无需任何外部 DB/Redis)。"""
        return cls(
            task_queue=InMemoryTaskQueue(),
            task_state_store=InMemoryRuntimeTaskStore(),
            session_ingress_store=InMemorySessionIngressStore(),
            session_history_store=InMemorySessionHistoryStore(),
            session_turn_result_store=InMemorySessionTurnResultStore(),
            completion_event_store=InMemoryRuntimeCompletionEventStore(),
            subagent_run_store=InMemorySubagentRunStore(),
            tool_state_store=InMemoryToolStateStore(),
            tool_approval_store=InMemoryToolApprovalStore(),
            work_item_store=InMemoryWorkItemStore(),
        )
