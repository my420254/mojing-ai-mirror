"""禁止大模型自行约束的确定性安全边界: 流式处方药拦截与不可信工具围栏/哨兵。

本模块是 Mojing 智能体系统的确定性安全防护网。
大模型存在不可控的幻觉和越狱风险，因此绝不能将安全合规完全寄托于提示词约束。
本模块提供确定性的流式敏感词前缀拦截、外部不可信输入安全隔离围栏，
以及单轮提示词泄露动态金丝雀哨兵机制，在输入输出两端构筑坚固的代码级防御体系。
"""

from Mojing.safety.stream_gate import StreamSafetyGate
from Mojing.safety.untrusted import (
    fence_untrusted,
    leak_canary_instructions,
    new_leak_canary,
    redact_canary,
    scrub_assistant_canary,
    unwrap_untrusted,
)

__all__ = [
    "StreamSafetyGate",
    "fence_untrusted",
    "leak_canary_instructions",
    "new_leak_canary",
    "redact_canary",
    "scrub_assistant_canary",
    "unwrap_untrusted",
]
