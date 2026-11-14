"""
【InterruptPolicy 工具在途执行打断策略 (In-Flight Tool Interrupt Policy)】

================================================================================
【设计背景: 用户插话与取消时的"两难困境"】
当大模型发起了一个工具调用(例如正准备调外部 API),此时前台用户突然又发了一条新消息
或者直接点击了"停止生成(Stop)":
- 如果强行把所有在途任务全部 `cancel`(强制杀死):
  如果是纯只读查询(如查天气),杀掉没问题;
  但如果是一个具有外部资金扣减、数据库写操作或已入队的持久任务(如已经扣了库存),
  强行杀死会导致事务撕裂或业务数据不一致!
- 如果完全不打断,主循环又会被卡住几十秒,无法响应用户的急迫新诉求。

【SimpleClaw 的优雅二分策略 (cancel vs detach)】:
1. `cancel` (取消放弃等待):
   - 适用于纯只读查询(`sync_read`)。
   - 动作: 立即放弃等待该工具的返回值,主循环立刻脱身去响应用户的新输入。
2. `detach` (平滑脱钩后台续跑):
   - 适用于已落盘的异步长任务(`durable`)、具有副作用的写操作(`sync_write`)或破坏性工具(`destructive`)。
   - 动作: 主循环停止傻等,释放前台对话;但允许后台任务在后台默默跑完并落盘,
     确保业务系统的强一致性与幂等性,绝不留下数据半成品烂尾!
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Literal

from simpleclaw.tools.base import ToolResult

if TYPE_CHECKING:
    from simpleclaw.tools.base import Tool

# 打断策略枚举:
# - "cancel": 丢弃放弃等待(只读查询)
# - "detach": 脱钩放行后台运行(持久化写操作/长任务)
InterruptPolicy = Literal["cancel", "detach"]

# 需要触发 detach 脱钩保护的工具大类集合
_DETACH_CATEGORIES = {"async_task", "sync_write"}


def is_interrupted(interrupt_event: asyncio.Event | None) -> bool:
    """快速检查外部是否已触发了轮次打断事件。"""
    return interrupt_event is not None and interrupt_event.is_set()


def interrupt_policy_for(tool: "Tool | None") -> InterruptPolicy:
    """根据工具的元数据属性,智能推导其被打断时的行为策略。

    【判定规则】:
    1. 工具为空: 默认 "cancel";
    2. execution_mode == "durable"(持久化后台任务): 必须 "detach",任务已入库排队,后台继续算;
    3. 工具分类属于 async_task 或 sync_write: 必须 "detach",保护数据完整性;
    4. 工具标记为 destructive (具有破坏性/写副作用): 必须 "detach";
    5. 其他常规查询工具: "cancel",极速释放响应。
    """
    if tool is None:
        return "cancel"
    if str(getattr(tool, "execution_mode", "inline") or "inline") == "durable":
        return "detach"
    category = str(getattr(tool, "tool_category", "") or "sync_read").strip()
    if category in _DETACH_CATEGORIES:
        return "detach"
    if bool(getattr(tool, "destructive", False)):
        return "detach"
    return "cancel"


def interrupted_result(tool_name: str, stage: str) -> ToolResult:
    """生成工具被打断未执行完成时的模型可见回执 (Interrupted ToolResult)。

    【参数】:
        tool_name (str): 被打断的工具名称。
        stage (str): 打断发生的阶段标识(如 `"pre_execution"`, `"in_flight"` 等)。

    【核心保证】:
    - `ok=False`: 明确告知模型工具未能顺利产出常规业务数据;
    - `persist_to_history=False`: 此类中断垃圾回执不落盘存入会话历史,避免污染多轮上下文!
    """
    return ToolResult(
        content=json.dumps(
            {
                "ok": False,
                "action": "interrupted",
                "status": stage,
                "tool": tool_name,
                "error": f"Tool '{tool_name}' skipped after turn interrupt ({stage})",
            },
            ensure_ascii=False,
        ),
        ok=False,
        persist_to_history=False,
    )
