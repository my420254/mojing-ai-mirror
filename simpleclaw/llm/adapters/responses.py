"""
【Responses API 输入适配器 (Responses Protocol Adapter)】

================================================================================
【一、模块定位与设计背景】
本模块专为「火山引擎豆包 Responses API 规范 (/api/v3/chat/responses)」量身定制。

与 OpenAI 诞生于 2020 年的经典 Chat 协议不同,火山引擎豆包的 Responses API 是为更现代的
智能体(Agent)场景全新设计的下一代协议标准：
1. 彻底去中心化：对话流不再局限于只有角色发言,而是将“消息”、“工具调用”、“工具产出”
   视为平等的顶层实体(Flat Item-Based Pipeline);
2. 原生多模态统一：将文本、图片、文件、音频等统一度量衡为 `input_text`、`input_image`、`input_file`;
3. 工具结果支持多媒体：工具执行返回的结果不仅可以是文字,还可以携带真实的物理图片/报表
   (如皮肤检测工具返回一张带有标记的分析图),协议原生支持将其作为多模态输出回填给大模型。

本模块承担 SimpleClaw 内部强类型对象与火山引擎 Responses API 规范之间的精准双向映射与容错清洗。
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
    tool_media_content,
)


def runtime_content_to_responses(content: str | list[RuntimeContentBlock]) -> str | list[dict[str, Any]]:
    """将 SimpleClaw 内部的内容块列表映射为符合 Responses API 规范的多模态内容列表。

    【参数说明】
    - content (str | list[RuntimeContentBlock]):
        - 若为纯字符串 (str)：代表纯文本消息(如普通的问答对)。
        - 若为列表 (list[RuntimeContentBlock])：代表多模态混合消息(包含图文混排、文件附件等)。

    【返回值说明】
    - 返回值 (str | list[dict[str, Any]]):
        - 纯文本时：直接原样返回字符串(如 "你好");
        - 多模态时：返回符合火山引擎 Responses 规范的结构化字典列表,例如：
          [
              {"type": "input_text", "text": "请分析这张用户的脸颊红血丝照片："},
              {"type": "input_image", "image_url": "https://tos-cn-beijing.volces.com/..."},
              {"type": "input_file", "file_url": "https://tos-cn-beijing.volces.com/.../report.pdf"}
          ]

    【字段映射与清洗规则详解】
    1. 纯字符串快路径：直接返回原字符串,避免无谓的对象构造;
    2. text 块清洗：必须执行 `block.text.strip()` 检测,剔除没有任何实际语义的空白字符块;
       映射为 `{"type": "input_text", "text": block.text}`;
    3. image 块映射：优先取 `block.url`(如 TOS 对象存储链接),次选 `block.data`(base64 编码);
       映射为 `{"type": "input_image", "image_url": url}`;
    4. file 文件块与兜底防崩：
       - 若包含可访问的 `file_url`,映射为 `{"type": "input_file", "file_url": url}`;
       - 若文件缺少合法 URL(如仅存在本地文件句柄或私有路径),直接调用 `_summarize_block`
         降级转为 `input_text` 描述,绝不向火山 API 发送 `file_url: ""` 导致服务端抛出 400 校验异常！
    5. 未知类型兜底：对于任何未来扩展的未知块,均自动提取关键摘要作为 `input_text` 兜底保底,
       确保数据不丢失、服务不崩溃。
    """
    # 1. 快速直通路径：若入参本来就是普通文本,直接返回,零转换损耗
    if isinstance(content, str):
        return content

    parts: list[dict[str, Any]] = []
    
    # 2. 遍历每一个强类型多模态块,按火山引擎专属契约进行字段转译
    for block in content:
        # 2.1 文本内容块：映射为 input_text
        if block.type == "text":
            # 过滤纯空格换行,节省 Token 并提升模型注意力
            if block.text.strip():
                parts.append({"type": "input_text", "text": block.text})
                
        # 2.2 图片内容块：映射为 input_image
        elif block.type == "image":
            # 兼容 TOS 外部直链或本地 Base64 Data URL
            url = block.url.strip() or block.data.strip()
            if url:
                if url.startswith("http://tmp/") or url.startswith("wxfile://"):
                    parts.append({"type": "input_text", "text": "【用户上传了一张本地临时照片】"})
                else:
                    parts.append({"type": "input_image", "image_url": url})
                
        # 2.3 文件内容块：映射为 input_file(带降级防御)
        elif block.type == "file":
            url = block.url.strip()
            # 只有具备合法下载外链的文件才能以 input_file 发送给模型多模态解析
            if url:
                parts.append({"type": "input_file", "file_url": url})
            else:
                # 缺失外链时,安全降级为文字描述摘要,杜绝空 URL 引发接口报错
                parts.append({"type": "input_text", "text": _summarize_block(block)})
                
        # 2.4 未知或实验性内容块：全量兜底保障
        else:
            parts.append({"type": "input_text", "text": _summarize_block(block)})

    # 3. 兜底保护：若全量过滤后没有任何有效内容,返回空字符串 "",避免发送空数组
    return parts or ""


def runtime_items_to_responses(items: list[RuntimeInputItem]) -> list[dict[str, Any]]:
    """将 SimpleClaw 内部的运行时项列表转换为完全符合火山引擎 Responses API 规范的输入项列表。

    【参数说明】
    - items (list[RuntimeInputItem]):
        SimpleClaw 内部的多轮对话事件流,按发生先后顺序包含：
        - RuntimeMessageItem: 对话交互消息(用户提示词、系统提示词、模型回复)
        - RuntimeFunctionCallItem: 模型发起的工具调用记录
        - RuntimeFunctionOutputItem: 本地工具执行后的返回值与多媒体产物

    【返回值说明】
    - 返回值 (list[dict[str, Any]]):
        可直接作为火山引擎 SDK `client.responses.create(input=...)` 参数的纯净字典列表。
        每一项均具备顶级 `type` 字段(平铺结构,无需任何层级嵌套包装)。

    【三大实体映射规范详解】
    1. `RuntimeMessageItem` 映射为 `type: "message"`:
       - 结构：`{"type": "message", "role": item.role, "content": ...}`
       - content 支持纯文本与通过 `runtime_content_to_responses` 生成的多模态数组。
       - 空内容防御：若 content 洗出来为空字符串,直接跳过不发送。

    2. `RuntimeFunctionCallItem` 映射为 `type: "function_call"`:
       - 结构：`{"type": "function_call", "call_id": "...", "name": "...", "arguments": "...", "status": "..."}`
       - 核心差异：**完全独立成项！** 不需要像 OpenAI 那样非得塞在 assistant 消息的 `tool_calls` 里面！
       - arguments 序列化：使用 `json.dumps(item.arguments, ensure_ascii=False)` 格式化为 JSON 字符串。

    3. `RuntimeFunctionOutputItem` 映射为 `type: "function_call_output"`:
       - 结构：`{"type": "function_call_output", "call_id": "...", "output": "...", "status": "..."}`
       - 多模态输出能力(行业领先设计)：
         如果工具执行产出了媒体附件(如相机拍到的照片、绘制的肤质走势图表 `item.media`),
         本函数会通过 `_tool_output_content_array` 自动将这些附件解构包装为多模态内容阵列,
         让豆包多模态模型能“亲眼看到”工具刚刚生成的图片产物！
    """
    result: list[dict[str, Any]] = []
    
    for item in items:
        # ======================================================================
        # 实体 1: 角色消息项 (RuntimeMessageItem)
        # ======================================================================
        if isinstance(item, RuntimeMessageItem):
            # 将消息内容转换为 Responses 格式(纯文本或多模态数组)
            content = runtime_content_to_responses(item.content)
            # 过滤空消息(例如模型没有生成文字直接触发工具)
            if content == "":
                continue
            result.append({
                "type": "message",      # 固定类型字面量
                "role": item.role,      # 角色标识 ("system" | "user" | "assistant")
                "content": content,     # 文本正文或多模态内容列表
            })
            continue

        # ======================================================================
        # 实体 2: 工具调用项 (RuntimeFunctionCallItem)
        # ======================================================================
        if isinstance(item, RuntimeFunctionCallItem):
            result.append({
                "type": "function_call",    # Responses 原生顶层类型
                "call_id": item.call_id,    # 调用唯一标识(如 "call_550w")
                "name": item.name,          # 调用的目标工具名称
                # 火山 API 规定 arguments 必须为标准 JSON 字符串
                "arguments": json.dumps(item.arguments, ensure_ascii=False),
                "status": item.status,      # 状态通常为 "completed"
            })
            continue

        # ======================================================================
        # 实体 3: 工具结果项 (RuntimeFunctionOutputItem)
        # ======================================================================
        if isinstance(item, RuntimeFunctionOutputItem):
            output: str | list[dict[str, Any]] = item.output
            # 核心特性：如果工具返回结果携带了图片/视频/音频等物理媒体(media 列表)
            # 调用专门的打包函数,将其封装为符合火山规范的多模态输出图文块列表
            if item.media:
                output = _tool_output_content_array(item.output, item.media)
            result.append({
                "type": "function_call_output",     # Responses 原生顶层类型
                "call_id": item.call_id,            # 关联的函数调用 ID
                "output": output,                   # 文本结果或多模态内容阵列
                "status": item.status,              # 执行状态(如 "completed")
            })

    return result


def _tool_output_content_array(output: str, media: list) -> list[dict[str, Any]]:
    """【工具多模态结果打包器】将携带媒体附件的工具输出打包为 Responses 格式的多模态内容列表。

    【运作机制】
    1. 调用 SimpleClaw 运行时的 `tool_media_content(output, media)`,
       将工具输出文本与附件(如图片 URL/Base64)合并为标准的多模态块列表;
    2. 再调用 `runtime_content_to_responses` 将其转译为包含 `input_text` 和 `input_image` 的字典列表;
    3. 若返回的不是列表(如纯文本),保底包装为 `[{"type": "input_text", "text": content}]`。
    """
    content = tool_media_content(output, media)
    return runtime_content_to_responses(content) if isinstance(content, list) else [{"type": "input_text", "text": content}]


def _summarize_block(block: RuntimeContentBlock) -> str:
    """【兜底文本提取器】对未能直接识别的多媒体块提取可读摘要字符串作为兜底降级呈现。

    【作用】
    提取 type、media_id、source、detail 和 url 拼成单行摘要文本,确保异常或未知媒体数据不会静默丢失。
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
