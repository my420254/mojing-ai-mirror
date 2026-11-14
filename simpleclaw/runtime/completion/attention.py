"""
【完工事件注意力包渲染与注入器 (Runtime Completion Attention Provider)】

================================================================================
【一、模块定位与设计哲学】
当一个完工事件被路由策略判定为“不打扰当前聊天、转为在用户下一轮说话时告知”
（`next_turn_context` 或 `notify_or_next_turn` 在忙碌时降级）时：
- 如何把这个后台完成的事实，神不知鬼不觉地告诉下一轮的大模型？
- 本模块正是这个“信息搬运工”！
- 核心机制：
  1. 在 `ContextBuilder` 构建提示词时，调用 `collect_attention`；
  2. 从存储库中精准捞取属于当前会话的 `find_oldest_pending` 完工事件；
  3. 通过 `RuntimeCompletionRenderer` 渲染为严谨规范的 Markdown 提示词小卡片；
  4. 包装为单轮生命周期的注意力数据包 (`AttentionPacket(lifetime="one_turn")`)，
     插在对话历史之后 (`placement="after_history"`)；
  5. 捞取成功后，立刻调用 `mark_provider_consumed` 将该事件标记为已消费，
     杜绝在后续轮次中重复出现！
================================================================================
"""

from __future__ import annotations

from typing import Protocol

from simpleclaw.context.providers import AttentionPacket, AttentionPlacement, ContextBuildContext
from simpleclaw.runtime.completion.event import RuntimeCompletionDeliveryPolicy, RuntimeCompletionEvent
from simpleclaw.runtime.completion.store import RuntimeCompletionEventStore

# 允许作为上下文注意力注入的递送策略集合
_ATTENTION_DELIVERY_POLICIES: set[RuntimeCompletionDeliveryPolicy] = {
    "next_turn_context",
    "notify_or_next_turn",
}


class RuntimeCompletionRenderer(Protocol):
    """完工事件提示词渲染器契约 (Protocol)"""
    def render(self, event: RuntimeCompletionEvent) -> str: ...


class DefaultRuntimeCompletionRenderer:
    """默认开箱即用的完工事件提示词文本渲染器

    【大厂规范提示词引导】
    在结尾强引导：“请只围绕这条后台任务状态进行回应，不要把它和其他任务状态混合”，
    防止大模型产生幻觉把多个异步任务张冠李戴。
    """

    def render(self, event: RuntimeCompletionEvent) -> str:
        """将事件格式化为结构化提示词片段"""
        lines = [
            "【后台任务完成状态】",
            f"- 任务类型：{event.task_type}",
            f"- 任务状态：{event.status}",
            f"- 摘要：{event.summary}",
        ]
        if event.reminder_text:
            lines.append(f"- 提醒意图：{event.reminder_text}")
        if event.error:
            lines.append(f"- 错误：{event.error}")
        lines.append("请只围绕这条后台任务状态进行回应，不要把它和其他任务状态混合。")
        return "\n".join(lines)


class RuntimeCompletionAttentionProvider:
    """将挂起的异步完工事件作为单轮 AttentionPacket 注入大模型上下文"""

    def __init__(
        self,
        *,
        store: RuntimeCompletionEventStore,
        renderer: RuntimeCompletionRenderer | None = None,
        source: str = "runtime_completion",
        priority: int = 20,
        placement: AttentionPlacement = "after_history",
    ) -> None:
        """初始化注意力提供者

        Args:
            store: 完工事件存储库。
            renderer: 提示词文本渲染器（默认 DefaultRuntimeCompletionRenderer）。
            source: 注意力包来源标记。
            priority: 优先级权重（默认 20，温和注入）。
            placement: 提示词放置位置（默认 after_history，贴在历史消息之后）。
        """
        self._store = store
        self._renderer = renderer or DefaultRuntimeCompletionRenderer()
        self._source = source
        self._priority = priority
        self._placement = placement

    async def collect_attention(self, ctx: ContextBuildContext) -> list[AttentionPacket]:
        """从存储库中收集当前会话待消费的最早完工事件并生成注意力包

        Args:
            ctx (ContextBuildContext): 当前上下文构建环境。

        Returns:
            list[AttentionPacket]: 注意力数据包列表（若无待消费事件或已过期则返回空列表）。
        """
        # 1. 查询当前会话中允许通过 attention 注入的最早一条 pending 完工事件
        event = await self._store.find_oldest_pending(
            tenant_key=ctx.tenant_key,
            session_key=str(ctx.metadata.get("session_key") or ctx.cache_session_key or ""),
            delivery_policies=_ATTENTION_DELIVERY_POLICIES,
        )
        if event is None:
            return []
            
        # 2. 检查事件是否已超时过期
        if event.is_expired():
            await self._store.mark_expired(event.event_id)
            return []
            
        # 3. 渲染结构化提示词文本
        content = self._renderer.render(event)
        
        # 4. 核心状态翻转：标记该完工事件已通过 provider 消费入账，防止下一轮重复弹出！
        await self._store.mark_provider_consumed(event.event_id)
        
        # 5. 组装并返回单轮生命周期 (lifetime="one_turn") 的注意力数据包
        return [
            AttentionPacket(
                content=content,
                source=self._source,
                priority=self._priority,
                lifetime="one_turn",
                placement=self._placement,
                metadata={
                    "completion_event_id": event.event_id,
                    "task_id": event.task_id,
                    "task_type": event.task_type,
                    "status": event.status,
                },
            )
        ]
