"""Mojing 垂直业务领域子智能体(Subagent)编排子包。

本子包收口业务子智能体目录描述、运行时请求/结果协议及作用域键计算工具，
为深度报告、肌肤日记及夜间记忆整理子智能体提供统一的数据契约。
"""

from Mojing.subagent.catalog import (
    SUBAGENT_CATALOG,
    SubagentDescriptor,
    dream_conversation_subagents,
    get_subagent_descriptor,
)
from Mojing.subagent.runtime import (
    SubagentArtifact,
    SubagentRunRequest,
    SubagentRunResult,
    subagent_run_scope_key,
)

__all__ = [
    "SUBAGENT_CATALOG",
    "SubagentArtifact",
    "SubagentDescriptor",
    "SubagentRunRequest",
    "SubagentRunResult",
    "dream_conversation_subagents",
    "get_subagent_descriptor",
    "subagent_run_scope_key",
]
