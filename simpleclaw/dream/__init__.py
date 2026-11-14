"""
【SimpleClaw 梦境离线进化引擎 (Dream Offline Consolidation Module)】

================================================================================
【设计背景与类脑启发 (Neuromorphic & Sleep Consolidation)】
在认知神经科学中,人类大脑在清醒时负责高强度的外部交互与短时记忆捕获,
而在睡眠(尤其是慢波睡眠与快速眼动期 REM 睡眠,即"做梦")时,海马体会向大脑皮层回放白天的经历,
进行「记忆固化 (Memory Consolidation)」、「错误反思与教训沉淀」、「常识泛化与顿悟」。

传统的 AI Agent 普遍缺乏这种"夜间沉淀与自我反思"机制:
- 白天与用户聊完后,知识永远死板地躺在历史记录里;
- 犯过的错误(如调某个 API 传错了参数)在下周甚至下一分钟还会重复犯;
- 零碎的用户偏好(如"今天说不吃辣,明天说胃不好")无法升华提炼为系统性的用户画像。

================================================================================
【Dream 架构的四大核心柱石】
1. 信号与候选人 (DreamSignal & DreamCandidate):
   - 监听系统变化(会话空闲、滑窗记忆积压、定时任务到期),发射弱信号并转化为候选任务。
2. 准入与风控策略 (DreamAdmissionPolicy):
   - 核心铁律: 「梦境永远臣服于清醒的用户输入 (Dream yields to User)」!
   - 当检测到用户正在输入、会话繁忙、已有同作用域在跑或处于冷却冷却期时,坚决拒签或让道。
3. 调度与排队执行 (DreamScheduler & DreamExecutor):
   - 协调候选人准入,转化为正式的 `DreamJob`,既可走分布式后台任务队列,也可本地同步消费。
4. 衍生认知产物 (DreamArtifact):
   - 梦境执行后的产出(如总结、偏好、踩坑教训、技能候选)严格遵循状态流转:
     `draft(草稿)` -> `validated(校验通过)` -> `applied(正式生效)` -> `rejected(驳回)`。
"""

from simpleclaw.dream.executor import DreamExecutor, DreamRunner
from simpleclaw.dream.policy import (
    DreamAdmissionContext,
    DreamAdmissionDecision,
    DreamAdmissionPolicy,
)
from simpleclaw.dream.protocol import (
    DreamArtifact,
    DreamArtifactStatus,
    DreamArtifactType,
    DreamCandidate,
    DreamJob,
    DreamResult,
    DreamStatus,
    DreamTrigger,
    dream_scope_key,
)
from simpleclaw.dream.scheduler import DreamScheduleResult, DreamScheduler
from simpleclaw.dream.signal import DreamSignal, DreamSignalPriority
from simpleclaw.dream.store import DreamStore, InMemoryDreamStore

__all__ = [
    # 准入上下文、准入决策与准入策略
    "DreamAdmissionContext",
    "DreamAdmissionDecision",
    "DreamAdmissionPolicy",
    # 梦境产物、候选人与实体定义
    "DreamArtifact",
    "DreamArtifactStatus",
    "DreamArtifactType",
    "DreamCandidate",
    "DreamJob",
    "DreamResult",
    "DreamStatus",
    "DreamTrigger",
    # 调度器与执行器
    "DreamExecutor",
    "DreamRunner",
    "DreamScheduleResult",
    "DreamScheduler",
    # 触发信号与优先级
    "DreamSignal",
    "DreamSignalPriority",
    # 存储接口与内存测试实现
    "DreamStore",
    "InMemoryDreamStore",
    # 作用域键生成工具
    "dream_scope_key",
]
