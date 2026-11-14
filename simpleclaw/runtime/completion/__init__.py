"""
【异步任务完成事件路由子模块 (Runtime Completion Routing)】

================================================================================
【一、模块定位与设计哲学】
当一个耗时 30 秒的后台异步任务（如复杂的深度识图、数据同步）完成时，系统面临一个核心决策：
“这个刚出炉的结果，应该在什么时候、以什么方式告诉用户或大模型？”

本子模块建立了行业领先的「任务结果智能分流与提醒引擎」：
1. `RuntimeCompletionEvent`: 任务完成事实契约；
2. `RuntimeCompletionRoutePolicy`: 智能路由决策策略。
   - 如果用户当前正忙着和智能体高频对话：不打断用户，将结果静默沉淀，降级为在用户下一次发话时通过 AttentionPacket 注入提示词（`next_turn_context`）；
   - 如果用户当前空闲发呆：智能体主动发起会话敲门（`system_activation`），主动弹窗通知用户“您刚才请求的报告已生成好”！
3. `RuntimeCompletionRouter`: 路由发布与状态对齐调度器。
4. `RuntimeCompletionAttentionProvider`: 负责将未消费的完成事件渲染为紧凑的注意力数据包，注入到 Prompt 尾部。
================================================================================
"""

from simpleclaw.runtime.completion.attention import (
    DefaultRuntimeCompletionRenderer,
    RuntimeCompletionAttentionProvider,
    RuntimeCompletionRenderer,
)
from simpleclaw.runtime.completion.event import (
    RuntimeCompletionConsumeStatus,
    RuntimeCompletionDeliveryPolicy,
    RuntimeCompletionEvent,
    RuntimeCompletionStatus,
    make_completion_event_id,
)
from simpleclaw.runtime.completion.policy import (
    DefaultRuntimeCompletionRoutePolicy,
    RuntimeCompletionRouteDecision,
    RuntimeCompletionRouteDecisionAction,
    RuntimeCompletionRoutePolicy,
)
from simpleclaw.runtime.completion.router import (
    RuntimeCompletionActivationTerminalHandler,
    RuntimeCompletionRouteResult,
    RuntimeCompletionRouter,
    SessionStateReader,
    SystemActivationSink,
)
from simpleclaw.runtime.completion.store import (
    InMemoryRuntimeCompletionEventStore,
    RuntimeCompletionEventStore,
)

__all__ = [
    # 渲染器与注意力提供者
    "DefaultRuntimeCompletionRenderer",
    "RuntimeCompletionAttentionProvider",
    "RuntimeCompletionRenderer",
    # 策略与决策
    "DefaultRuntimeCompletionRoutePolicy",
    "RuntimeCompletionRouteDecision",
    "RuntimeCompletionRouteDecisionAction",
    "RuntimeCompletionRoutePolicy",
    # 事件协议与生命周期状态
    "RuntimeCompletionConsumeStatus",
    "RuntimeCompletionDeliveryPolicy",
    "RuntimeCompletionEvent",
    "RuntimeCompletionStatus",
    "make_completion_event_id",
    # 路由引擎与终端状态回填器
    "RuntimeCompletionActivationTerminalHandler",
    "RuntimeCompletionRouteResult",
    "RuntimeCompletionRouter",
    "SessionStateReader",
    "SystemActivationSink",
    # 存储库
    "InMemoryRuntimeCompletionEventStore",
    "RuntimeCompletionEventStore",
]
