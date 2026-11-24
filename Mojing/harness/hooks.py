"""轮次后置钩子(PostrunHook)与执行上下文(TurnContext)契约定义：用于对话回合结束后的后台异步处理。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class TurnContext:
    """单个对话回合完成后传递给各 PostrunHook 钩子的只读/快照上下文数据。"""

    tenant_key: str
    session_key: str
    user_message: str
    assistant_reply: str
    media: list[str] = field(default_factory=list)
    first_token_reply: str = ""
    main_assistant_reply: str = ""
    postprocess_hints: list[dict] = field(default_factory=list)
    tool_calls: list[dict] = field(default_factory=list)
    tool_results: list[dict] = field(default_factory=list)
    tool_invocations: list[dict] = field(default_factory=list)
    runtime_tasks: list[dict] = field(default_factory=list)
    recent_qa: list[dict] = field(default_factory=list)


class PostrunHook(ABC):
    """回合完成后触发的后台扩展任务抽象接口(如记忆提取、统计上报等)。"""

    @abstractmethod
    async def on_turn_end(self, ctx: TurnContext) -> None:
        ...
