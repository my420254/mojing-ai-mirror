"""
【SimpleClaw 规范化流式分块协议 (Normalized Streaming Chunks)】

================================================================================
【设计背景: 异构大模型流式输出的统一抽象】
不同大模型厂商在流式 (Server-Sent Events, SSE) 返回数据时,其协议格式存在巨大差异:
- 传统 OpenAI Chat API: 工具调用的 JSON 参数被切碎成几十个 `tool_calls[0].function.arguments` 的微小碎片;
- 火山引擎 Responses API: 文本走增量 `response.output_text.delta`,而工具调用则在最终完成事件中成块到达;
- 某些国产或本地大模型: 不支持原生 Function Calling,直接在生成的纯文本中输出 `<tool>{"name": "search"}</tool>`。

如果让 Agent 主循环去处理这些五花八门的底层细节,代码复杂度会指数级膨胀!
SimpleClaw 将所有流式输出在 Driver 内部彻底抹平,统一向外 yield 两种纯粹的数据块:
1. `TextChunk`: 人类自然语言的流式文本碎片,前端收到即可无缝打字机渲染。
2. `ToolCallChunk`: 已经累积完整、且参数已经过 JSON 反序列化解析完毕的完整工具调用!

上层 ReAct 主循环无需关心底层是哪家模型、是哪种协议,只需无脑消费 Chunk 即可!
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class TextChunk:
    """来自大语言模型的流式文本增量块 (Text Delta Chunk)。

    【属性详解】:
        token (str):
            【作用】当前推送的一个或几个字符/单词片段。
            【前端交互】前端拿到后可直接 `div.innerText += chunk.token` 实现丝滑的打字机输出效果。
    """

    token: str


@dataclass
class ToolCallChunk:
    """完整且已完全装配完毕的工具调用块 (Complete Tool Call Chunk)。

    【核心保证 (Guaranteed Atomicity)】:
    LLMProvider 在向外 yield 抛出本对象之前,必须已经在驱动内部完成了以下三项脏活累活:
    1. 收集了跨多帧推送的全部碎片 JSON 文本;
    2. 使用 `json_repair` 或 `json.loads` 成功修复并解析成了强类型的 Python 字典;
    3. 校验了工具 ID 与名称的完整性。

    【属性详解】:
        id (str):
            【作用】模型厂商为本次工具调用分配的全局唯一调用 ID(例如 `"call_98765"`),
            后续执行完毕生成 `ToolResultMessage` 时必须携带此 ID 以便模型匹配结果。
        name (str):
            【作用】模型请求调用的工具名称(例如 `"analyze_image"`, `"load_skill"` 等)。
        arguments (dict):
            【作用】解析后的结构化工具入参字典(例如 `{"name": "skincare_cabinet"}`)。
    """

    id: str
    name: str
    arguments: dict


# 联合类型: 流式迭代器的统一出参规范
Chunk = TextChunk | ToolCallChunk
