"""轻量 TTFT (首字时间 / Time to First Token) 高精度计时工具。

【架构设计原理 (ContextVars 跨协程透传)】:
一轮对话从网关进入、经过调度器、到达 LLM Driver，中间跨越多个微秒级与毫秒级协程。
如果层层修改函数入参传递 `start_time`，会导致签名污染与代码严重耦合。
本模块利用 Python 标准库 `contextvars.ContextVar`，将一轮对话的起始时刻绑定在当前的
`asyncio.Task` 上下文中。深层模块 (如 `VolcengineLLM.stream`) 无需感知上层调用栈即可无感
获取高精度的相对耗时。

用法：
    from simpleclaw.core.timing import mark_turn_start, elapsed_ms

    # 1. 业务入口记录起始时刻
    mark_turn_start()

    # 2. 任意深层位置无感打点
    logger.info("⏱ ttft llm.prepared +{}ms", elapsed_ms())
"""

from __future__ import annotations

import time
from contextvars import ContextVar

# 协程隔离的会话轮次起始高精度计时戳 (秒)
_turn_start: ContextVar[float | None] = ContextVar("turn_start", default=None)


def mark_turn_start() -> None:
    """在一轮对话入口调用，使用高精度单调时钟 (perf_counter) 记录起始时刻。"""
    _turn_start.set(time.perf_counter())


def elapsed_ms() -> int:
    """返回从 mark_turn_start 到现在经过的毫秒数；未标记则返回 -1。"""
    start = _turn_start.get()
    if start is None:
        return -1
    return int((time.perf_counter() - start) * 1000)
