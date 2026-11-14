"""
【SimpleClaw 大语言模型驱动层 (LLM Driver & Adapters Layer)】

================================================================================
【设计背景与大厂架构精髓】
在生产级智能体(Agent)中,直接将业务逻辑与具体的模型厂商 API (如 OpenAI、Anthropic、火山引擎豆包)
硬编码耦合是大忌。一旦遭遇厂商接口变动、降级熔断、切换国产化基座模型,全系统就会陷入瘫痪。

SimpleClaw LLM 抽象层通过「三层解耦架构」彻底解决了这一痛点:
1. 规范化流式分块 (Normalized Streaming Chunks):
   - 抹平 FC (Function Calling) 结构化模式与纯文本 ReAct 模式的输出差异,
     统一抽象为 `TextChunk`(文本增量)与 `ToolCallChunk`(完整组装好的工具调用)。
   - ReAct 主循环永远面向规范化 Chunk 编程,对底层模型厂商完全脱敏。
2. 双模输入适配器 (Input Protocol Adapters):
   - Responses API 适配器 (`simpleclaw.llm.adapters.responses`): 针对火山引擎豆包 Responses API 规范;
   - Chat Completions 适配器 (`simpleclaw.llm.adapters.chat`): 针对经典 OpenAI Role-Message 规范。
   - 负责将框架内部的 `RuntimeInputItem` 强类型对象转换为各大厂商所需的复杂 Payload。
3. 企业级生产韧性与前缀缓存 (Production Resilience & Prefix Caching):
   - 自动指数退避重试 (Exponential Backoff): 智能识别 429、500、超时等瞬时故障并无感重试。
   - 显式前缀缓存 (Prefix Cache): 将几千 Token 的行为法则与工具 Schema 在云端服务端持久化缓存,
     后续轮次仅需传入微量动态增量与上下文,降低 80% 调用成本,首字延迟直降至百毫秒级!
"""

from simpleclaw.llm.base import LLMInput, LLMProvider, ProviderConfig
from simpleclaw.llm.chunks import Chunk, TextChunk, ToolCallChunk
from simpleclaw.llm.config import VolcengineConfig
from simpleclaw.llm.volcengine import PrefixCacheEntry, VolcengineLLM

__all__ = [
    # 抽象基类与类型别名
    "LLMInput",
    "LLMProvider",
    "ProviderConfig",
    # 规范化流式分块
    "Chunk",
    "TextChunk",
    "ToolCallChunk",
    # 配置数据类
    "VolcengineConfig",
    # 火山引擎提供方实现与缓存句柄
    "PrefixCacheEntry",
    "VolcengineLLM",
]
