"""
【SimpleClaw 模型协议适配器子模块 (Model Protocol Adapters)】

================================================================================
【设计职责与防腐层理念 (Anti-Corruption Layer, ACL)】
在领域驱动设计 (DDD) 中,连接外部异构系统(如各种不同模型提供方的专属 REST API)时,
必须设立严密的「防腐层」:
1. 「严禁污染主循环」:
   框架内部统一使用强类型运行时项 (`RuntimeInputItem`),包含文本块、图片多模态块、工具调用项、
   工具输出项等。
2. 「下游多态翻译」:
   - `simpleclaw.llm.adapters.responses`: 专用于对接字节跳动火山引擎豆包等 Responses API 格式。
   - `simpleclaw.llm.adapters.chat`: 专用于对接 OpenAI 传统 `/v1/chat/completions` 的 role 列表格式。
3. 「单向依赖原则」:
   适配器只负责做语法映射与类型降级转换,严禁在适配器内部夹带任何业务规则判断或流程控制逻辑。
"""

from simpleclaw.llm.adapters.chat import runtime_content_to_chat, runtime_items_to_chat
from simpleclaw.llm.adapters.responses import (
    runtime_content_to_responses,
    runtime_items_to_responses,
)

__all__ = [
    # OpenAI Chat Completions 规范适配方法
    "runtime_content_to_chat",
    "runtime_items_to_chat",
    # 火山引擎 / Responses API 规范适配方法
    "runtime_content_to_responses",
    "runtime_items_to_responses",
]
