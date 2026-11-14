"""
【Chat Completions 经典角色消息适配器 (Legacy Role-Message Adapter)】

================================================================================
【一、模块定位与核心设计哲学】
本模块负责 SimpleClaw 内部强类型对象与业界最通用的「OpenAI 经典 Chat 协议 (/v1/chat/completions)」
之间的无损双向转换。

无论底层对接的是 OpenAI 官方 (GPT-4o)、深度求索 (DeepSeek)、阿里通义千问 (Qwen)、
智谱 GLM、还是本地通过 vLLM / Ollama 托管的任何开源模型,它们都普遍遵循这套以 role 为核心的消息协议。

================================================================================
【二、OpenAI 协议的三大“苛刻痛点”与本模块的解决策略】
痛点 1: 工具调用的“寄生性”要求
- 规则:OpenAI 不允许工具调用作为独立项存在,必须作为 `tool_calls` 列表“寄生”在 `role: "assistant"` 消息中;
- 解决:本模块实现了状态暂存区 `pending_assistant`,将离散的函数调用项动态收集并装配进同一条 assistant 消息。

痛点 2: 多工具并发调用的“强聚合”约束
- 规则:如果大模型在一轮中同时并发发起了 3 个工具调用,OpenAI 严厉禁止将它们拆写为 3 条独立的 assistant 消息,
  否则直接报错 `400 Bad Request: Invalid message structure`!
- 解决:本模块的“状态暂存与刷新器 (Stateful Flush Pattern)”,保证同批次的所有工具调用 100% 聚合在同一条 assistant 消息中。

痛点 3: 多模态输入的异构性
- 规则:OpenAI 要求多模态文本与图片必须包装成 `[{"type": "text", "text": "..."}, {"type": "image_url", ...}]`;
- 解决:`runtime_content_to_chat` 逐块清洗、剥离空文本、转换 base64/URL,对于未知类型自动降级为文本摘要保底。
"""

from __future__ import annotations

import json
from typing import Any

from simpleclaw.runtime.items import (
    RuntimeContentBlock,
    RuntimeFunctionCallItem,
    RuntimeFunctionOutputItem,
    RuntimeInputItem,
    RuntimeMessageItem,
)


def runtime_content_to_chat(content: str | list[RuntimeContentBlock]) -> str | list[dict[str, Any]]:
    """将 SimpleClaw 内部的多模态内容块降级转换为符合 OpenAI Chat 格式的文本或字典列表。

    【参数说明】
    - content (str | list[RuntimeContentBlock]):
        - 若为纯字符串 (str):代表纯文本对话(如普通问答)。
        - 若为列表 (list[RuntimeContentBlock]):代表多模态输入(可能包含文本、图片、音频、文件等内容块)。

    【返回值说明】
    - 返回值 (str | list[dict[str, Any]]):
        - 纯文本时返回原字符串;
        - 多模态时返回形如以下结构的字典列表:
          [
              {"type": "text", "text": "请看这张图片"},
              {"type": "image_url", "image_url": {"url": "https://... 或 data:image/png;base64,..."}}
          ]
        - 若所有内容均为空白,则保底返回空字符串 `""`,避免向大模型发送无效空数组导致 400 校验错误。

    【数据清洗与兜底逻辑详解】
    1. 纯字符串快路径:直接原样返回,零内存开销;
    2. 文本清洗:对 `block.text` 进行 `strip()` 空白检测,过滤掉无意义的纯空格/空换行块,防止浪费 Token;
    3. 图片容错:优先取 `block.url`(网络图片链接),若无则取 `block.data`(base64 编码图片);
    4. 未知媒体降级兜底:如果传入了 OpenAI Chat 不支持的音频、视频或文件块,绝不抛异常崩溃,
       而是通过 `_summarize_block` 提取关键元数据拼接为文本描述块保底呈现。
    """
    # 1. 快速直通路径:如果本来就是纯文本字符串,直接返回,无需额外遍历装配
    if isinstance(content, str):
        return content

    parts: list[dict[str, Any]] = []
    
    # 2. 遍历每一个多模态内容块进行清洗与类型转译
    for block in content:
        # 2.1 文本块处理
        if block.type == "text":
            # 只有非空文本才追加,杜绝全是空白字符的幽灵块
            if block.text.strip():
                parts.append({"type": "text", "text": block.text})
                
        # 2.2 图片块处理
        elif block.type == "image":
            # 兼容网络链接 (url) 与 本地/内联 base64 字符串 (data)
            url = block.url.strip() or block.data.strip()
            if url:
                if url.startswith("http://tmp/") or url.startswith("wxfile://"):
                    parts.append({"type": "text", "text": "【用户上传了一张本地临时照片】"})
                else:
                    parts.append({"type": "image_url", "image_url": {"url": url}})
                
        # 2.3 兜底降级处理 (针对 audio, video, file 或其他自定义块)
        # OpenAI 标准 Chat 协议无法直接解析未注册的媒体块,必须将其“降维”转化为文字摘要描述
        else:
            summary = _summarize_block(block)
            if summary:
                parts.append({"type": "text", "text": summary})

    # 3. 兜底保护:如果整个列表经过过滤后全为空,返回空字符串 "",绝不返回空的 `[]`
    # (很多兼容 OpenAI 接口的开源网关若遇到 content=[] 会报 Schema 校验失败)
    return parts or ""


def runtime_items_to_chat(items: list[RuntimeInputItem]) -> list[dict[str, Any]]:
    """将 SimpleClaw 内部扁平离散的运行时项列表,重构转换为符合 OpenAI 规范的 role-message 字典列表。

    【参数说明】
    - items (list[RuntimeInputItem]):
        SimpleClaw 框架内部标准的多轮会话历史列表。包含以下三种强类型对象:
        1. RuntimeMessageItem: 角色消息(system、user、assistant)
        2. RuntimeFunctionCallItem: 大模型上一轮发起的工具调用请求
        3. RuntimeFunctionOutputItem: 本地工具执行后返回的物理结果

    【返回值说明】
    - 返回值 (list[dict[str, Any]]):
        完全符合 OpenAI `/v1/chat/completions` 请求体的 `messages` 数组,例如:
        [
            {"role": "system", "content": "..."},
            {"role": "user", "content": "..."},
            {"role": "assistant", "content": "好的,我来查询", "tool_calls": [...]},
            {"role": "tool", "tool_call_id": "...", "content": "..."}
        ]

    【核心状态机算法:Stateful Flush Pattern】
    为什么不能简单地用 `for item in items: result.append(...)`?
    因为在 SimpleClaw 内部,模型并发调用 3 个工具时,产生的是 3 个独立的 `RuntimeFunctionCallItem`。
    而 OpenAI 要求这 3 个调用必须紧凑地打包在同一个 `role: "assistant"` 消息的 `tool_calls` 字段中!
    
    算法机制:
    1. 暂存区:维护局部变量 `pending_assistant`,专门用来“攒”当前轮次的 assistant 消息和工具调用;
    2. 刷新时机 (`flush_assistant`):只要遇到“下一位不是工具调用”(如用户插话、工具执行结果、新的独立助手消息),
       就立刻将暂存区里的完整 assistant 消息压入结果集 `result` 并清空暂存区;
    3. 边界闭环:整个循环结束后,无条件执行一次 `flush_assistant()`,确保末尾挂起的工具调用绝不遗漏。
    """
    result: list[dict[str, Any]] = []
    
    # 状态机核心暂存区:暂存当前正在组装的 assistant 字典对象
    pending_assistant: dict[str, Any] | None = None
    # 记录当前暂存的 assistant 消息 ID,用于区分同一个 assistant 消息还是跨轮次的新消息
    pending_assistant_id = ""

    def flush_assistant() -> None:
        """【状态机排空动作】将暂存区内已装配完毕的 assistant 消息刷入最终结果集,并重置暂存指针。"""
        nonlocal pending_assistant, pending_assistant_id
        if pending_assistant is not None:
            result.append(pending_assistant)
            pending_assistant = None
            pending_assistant_id = ""

    # 开始逐项遍历处理 SimpleClaw 内部会话历史
    for item in items:
        
        # ======================================================================
        # 情况 1: 普通角色消息 (system / user / assistant)
        # ======================================================================
        if isinstance(item, RuntimeMessageItem):
            # 1.1 如果遇到 assistant 纯文本发言
            if item.role == "assistant":
                content = runtime_content_to_chat(item.content)
                # 过滤掉空回复(大模型有时只发起了 tool_calls 而没有前置文字,此时 content 为空)
                if content == "":
                    continue
                # 先把之前可能挂起的上一条 assistant 消息排空落盘
                flush_assistant()
                # 将当前 assistant 消息载入暂存区,等待后续可能紧跟的 tool_calls 合并
                pending_assistant = {
                    "role": "assistant",
                    "content": content,
                }
                pending_assistant_id = item.message_id
                continue

            # 1.2 如果遇到非 assistant 消息 (即 system 或 user 消息)
            # 说明上一轮智能体的发言已经彻底结束，立刻触发排空！
            flush_assistant()
            
            # 【核心优化机制：chat_content_ref 直通车 (Fast-Path Bypass)】
            # 为什么会有 chat_content_ref？
            # 1. 避免“脱裤子放屁”式的重复序列化：
            #    当前端或调用方传入的 user 消息本来就是 OpenAI 格式的标准多模态字典列表时
            #    （例如 [{"type": "text", "text": "..."}, {"type": "image_url", ...}]），
            #    ContextBuilder 会在将其拆为 RuntimeContentBlock 的同时，顺手将原始列表对象的内存引用
            #    存入 metadata["chat_content_ref"]。
            # 2. 零拷贝极致性能：
            #    当下游模型恰好是 OpenAI（即当前 chat.py 适配器工作）时，
            #    这里直接原封不动复用 chat_content_ref，省去循环解析和重新 new 字典的 CPU 开销！
            # 3. 原生私有字段无损保真：
            #    若第三方前端在字典中塞入了自定义扩展参数（如特定图片 ID、内联水印标记），
            #    走通用积木反解可能会遗漏未知字段，而直通车能确保 100% 原汁原味透传给 OpenAI！
            chat_content_ref = item.metadata.get("chat_content_ref") if item.metadata else None
            message = {
                "role": item.role,
                "content": chat_content_ref if chat_content_ref is not None else runtime_content_to_chat(item.content),
            }
            # 注入前缀缓存元数据(带有下划线前缀,供网关提取,不污染正常 Prompt)
            message.update(_chat_cache_metadata(item.metadata))
            result.append(message)
            continue

        # ======================================================================
        # 情况 2: 工具调用项 (RuntimeFunctionCallItem)
        # ======================================================================
        if isinstance(item, RuntimeFunctionCallItem):
            # 2.1 边界判定:判断这个工具调用是否属于当前暂存的 assistant 消息
            if pending_assistant is not None:
                # 如果这个调用明确指明了归属的父级消息 ID,且与当前暂存的不一致,说明跨轮次了,先排空!
                if item.parent_message_id:
                    if pending_assistant_id != item.parent_message_id:
                        flush_assistant()
                # 容错判断:如果暂存区已经有文本内容、但之前没工具调用,且当前项没有自己的文本,
                # 且存在明确的 ID 隔离,也进行安全排空
                elif (
                    pending_assistant_id
                    or (
                        pending_assistant.get("content")
                        and not pending_assistant.get("tool_calls")
                        and not item.content
                    )
                ):
                    flush_assistant()

            # 2.2 如果暂存区为空(说明模型这轮没有输出任何前置废话,直接就调了工具)
            # 主动创建一条标准的 assistant 消息骨架,content 设为模型伴随文本(若无则为空)
            if pending_assistant is None:
                pending_assistant = {"role": "assistant", "content": item.content, "tool_calls": []}
                pending_assistant_id = item.parent_message_id

            # 2.3 核心组装:将工具调用转化为 OpenAI 严苛要求的字典格式,挂载进 tool_calls 列表
            pending_assistant.setdefault("tool_calls", []).append({
                "id": item.call_id,             # 工具调用的唯一识别号 (如 "call_12345")
                "type": "function",             # OpenAI 固定字面量 "function"
                "function": {
                    "name": item.name,          # 工具名称 (如 "search", "write_file")
                    # OpenAI 要求 arguments 必须是 JSON 序列化后的字符串,绝不能传 Python 原生 dict!
                    "arguments": json.dumps(item.arguments, ensure_ascii=False),
                },
            })
            continue

        # ======================================================================
        # 情况 3: 工具结果项 (RuntimeFunctionOutputItem)
        # ======================================================================
        if isinstance(item, RuntimeFunctionOutputItem):
            # 工具结果必然出现在工具调用之后!因此必须先将前面组装好的 assistant 消息刷新入账
            flush_assistant()
            # 装配 OpenAI 标准的 role="tool" 消息
            result.append({
                "role": "tool",
                "tool_call_id": item.call_id,  # 关联匹配对应的函数调用 ID
                "content": item.output,         # 工具执行后的物理返回值文本
            })

    # ======================================================================
    # 循环收尾:最后一次防遗漏排空
    # ======================================================================
    # 如果会话列表以 assistant 的工具调用结尾(即还在等待工具执行),暂存区里还留有一条消息,必须排空入账!
    flush_assistant()
    return result


def _summarize_block(block: RuntimeContentBlock) -> str:
    """【兜底序列化工具】将 OpenAI Chat 无法原生支持的多模态块转化为结构化的纯文本描述。

    【设计考量】
    当用户或工具传入了音频、视频、专有文件等复杂媒体块时,如果直接抛弃,会导致大模型“视野缺失”;
    如果直接传给 OpenAI,会引发 400 Bad Request。
    因此本函数提取其关键元数据(类型、ID、来源、详情描述、URL)拼成一行文本,确保信息最大化留存。
    """
    parts = [f"type={block.type}"]
    if block.media_id:
        parts.append(f"id={block.media_id}")
    if block.source:
        parts.append(f"source={block.source}")
    if block.detail:
        parts.append(block.detail)
    if block.url:
        parts.append(block.url)
    return " ".join(parts)


def _chat_cache_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """【前缀缓存元数据清洗转换】将内部缓存追踪字段映射为带下划线的前缀字段。

    【设计背景与作用】
    在企业级高并发部署中,智能体系统通常会经过 API 网关或前缀缓存反向代理(如 Prompt Cache Proxy)。
    如果直接在 message 字典里传 `cache_lane` 等非标准字段,官方 OpenAI SDK 会抛出 `extra_fields` 校验警告;
    本函数将相关字段加上下划线 `_cache_*`,既让下游中间件能轻松捕获并执行缓存路由,
    又符合标准字典扩展规范,绝不影响模型生成的最终正文。
    """
    if not metadata:
        return {}
    result: dict[str, Any] = {}
    # 字段重命名映射字典
    mapping = {
        "cache_stable_prefix": "_cache_stable_prefix",  # 稳定不变的前缀提示词标识
        "cache_dynamic_tail": "_cache_dynamic_tail",    # 动态变化的尾部提示词标识
        "cache_tenant_key": "_cache_tenant_key",        # 多租户隔离键
        "cache_lane": "_cache_lane",                    # 缓存泳道标识(如 "fast_lane", "default")
        "cache_session_key": "_cache_session_key",      # 会话隔离键
    }
    for src, dst in mapping.items():
        if src in metadata:
            result[dst] = metadata[src]
    return result
