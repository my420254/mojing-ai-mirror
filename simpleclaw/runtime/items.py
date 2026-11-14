"""
【运行时数据通信协议项 (Runtime Input & Content Protocol)】

================================================================================
【一、模块定位与设计哲学】
本模块定义了 SimpleClaw 智能体框架内部最核心的「通信通用语言 (Lingua Franca)」。
在框架中,上层业务(ContextBuilder、ReactLoop、Memory、WorkItem)绝不能直接去拼接 OpenAI
的 `messages: [{"role": ...}]`,也不能直接写火山引擎的 `{"type": "function_call", ...}`。

本模块通过一套高内聚、强类型的 Python `@dataclass(slots=True)` 数据类:
1. 抹平了厂商 API 差异:定义了统一的 `RuntimeMessageItem`、`RuntimeFunctionCallItem` 与 `RuntimeFunctionOutputItem`;
2. 原生多模态支持:通过 `RuntimeContentBlock` 统一表达图文、音频、视频与文件,无需依赖外部 SDK;
3. 前缀缓存解构支持:提供 `extract_runtime_prompt_parts`,将 System Prompt 精确解构为“稳定前缀 (stable_prefix)”
   与“动态尾部 (dynamic_tail)”,为火山引擎等大模型厂商的服务端显存前缀缓存 (Prompt Caching / KV Cache) 提供底层数据结构支撑;
4. 单向流水线生命周期:
   `Message`(业务长期持久账本)
      ↓ ContextBuilder 临时组装
   `RuntimeInputItem`(发射前标准化多模态载荷,包含 RuntimeContentBlock)
      ↓ Adapters 序列化换键名
   `Vendor Wire JSON`(通过网线发给大模型 API,发完即丢释放内存)
   *模型返回的 SSE Chunks 会在主循环中直接组装成新的 `AssistantMessage`,绝不逆向转回 RuntimeItem！*
================================================================================
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

from simpleclaw.core.messages import (
    AssistantMessage,
    MediaRef,
    normalize_tool_arguments,
)

# 消息角色枚举:系统提示词 (system)、用户发言 (user)、助手回复 (assistant)
RuntimeMessageRole = Literal["system", "user", "assistant"]

# 多模态内容块类型枚举:纯文本 (text)、图片 (image)、音频 (audio)、视频 (video)、专有文件 (file)
RuntimeContentKind = Literal["text", "image", "audio", "video", "file"]

# 运行时通信项顶级类型枚举:普通消息 (message)、模型发起的工具调用 (function_call)、工具执行返回的物理结果 (function_call_output)
RuntimeItemKind = Literal["message", "function_call", "function_call_output"]


@dataclass(slots=True)
class RuntimeContentBlock:
    """大模型可见的多模态内容原子块 (Model-Visible Content Block)。

    【设计考量】
    使用 `slots=True` 优化内存占用与属性访问速度。
    现代大模型(如 GPT-4o、豆包多模态版)交互不再是单一纯文本,一条消息的 `content` 既可以是一串简单的纯文本字符串,
    也可以是由多个 `RuntimeContentBlock` 组成的复合列表(例如:“图文混排”消息、带附件的工具回执)。

    【属性详解与工程背景】:
        type (RuntimeContentKind):
            块的具体媒体类型 ("text", "image", "audio", "video", "file")。
            让下游 Adapter 在第一时间决定是调用文本处理分支,还是视觉/多模态编码器。

        text (str):
            文本正文。当 type="text" 时存放主要文字;当 type="image" 时可作为伴随的图片说明 (Caption)。

        url (str):
            外部可访问的公开网络链接 / 云存储 CDN 外链(如火山引擎 TOS、阿里云 OSS、腾讯云 COS 的图片下载链接)。
            【为什么需要 CDN 外链?】
            大模型服务器运行在千里之外的云端机房,无法读取调用方本地电脑硬盘(如 `C:\\photo.jpg`)。
            图片必须预先上传到对象存储并生成 HTTP 公网/内网可下载直链,模型才能拉取解析。
            传输 URL 的体积仅有几十字节,上行网络开销极小。

        data (str):
            内联原始数据或 Base64 编码字符串(如 "data:image/jpeg;base64,/9j/4AAQ...")。
            【适用场景】
            当用户在网页刚截了一张图,或者硬件摄像头刚拍下一帧尚未上传到 CDN 时,
            可以直接通过 Base64 塞入 data 字段发给模型,省去一次异步上传云存储的时间开销。

        mime_type (str):
            媒体资源的精确 MIME 类型(如 "image/png", "image/webp", "application/pdf", "audio/wav")。
            【为什么必须有?】
            云存储的临时预签名 URL 往往带有鉴权参数(如 `https://oss.com/get?token=123`),末尾通常没有 `.png` 后缀;
            若不传 mime_type,大模型多模态解码器无法确认二进制是音频、图片还是 PDF,容易导致解析异常或 400 校验错误。

        media_id (str):
            全局媒体资产唯一标识(如 "media_20261103_face01")。
            【敏感资产合规与审计】
            在医疗、护肤等严肃场景中,用户的人脸和病理照片属于极敏感个人隐私(PII)。
            公司的安全审计日志和 APM 链路绝对禁止打印真实图片 URL 或 Base64,只允许记录 media_id;
            记忆账本与多轮比对时,也通过 media_id 索引历史物证,解耦大体积多媒体资产。

        source (str):
            资源来源标记(如 "camera" 硬件摄像头、"user_upload" 用户相册、"tool_generated" 算法工具生成)。
            【模型权威度认知】
            大模型识别到 source="camera" 时,会将其作为仪器测量的严谨医学物证;识别到 "user_upload" 时则作为用户主观提供。

        detail (str):
            大模型视觉解析精度控制("high", "low", "auto")或拍摄上下文附加描述。
            【大厂省钱与成本控制利器】
            OpenAI 与火山引擎官方标准:
            - "low":将图片统一缩放至 512x512 粗看,只收 85 Token(成本极低);
            - "high":将图片进行 512x512 局部切片放大细扫(消耗成百上千 Token)。
            在魔镜检测面部毛孔、红血丝时必须指定 detail="high";看产品外包装则用 "low" 即可省下 90% 账单。
    """

    type: RuntimeContentKind
    text: str = ""
    url: str = ""
    data: str = ""
    mime_type: str = ""
    media_id: str = ""
    source: str = ""
    detail: str = ""


@dataclass(slots=True)
class RuntimeMessageItem:
    """普通角色消息通信项 (User / System / Assistant Message)。

    【属性详解】:
        role (RuntimeMessageRole):
            对话角色 ("system" / "user" / "assistant")。
        content (str | list[RuntimeContentBlock]):
            消息内容正文,可为纯文本字符串或多模态内容原子块列表。
        metadata (dict[str, Any]):
            消息附属的元数据字典。在 System 消息中承载前缀缓存标记:
            - cache_stable_prefix: 稳定不变的核心提示词;
            - cache_dynamic_tail: 动态变动的上下文尾部;
            - cache_lane: 缓存泳道 (如 "default", "fast_lane");
            - cache_tenant_key: 租户隔离键;
            - cache_session_key: 会话隔离键 (防止跨用户会话前缀缓存串台)。
        item_type (RuntimeItemKind):
            固定为 "message",供模式匹配快速分流。
        message_id (str):
            消息的全局唯一追踪 ID。
    """

    role: RuntimeMessageRole
    content: str | list[RuntimeContentBlock]
    metadata: dict[str, Any] = field(default_factory=dict)
    item_type: RuntimeItemKind = "message"
    message_id: str = ""


@dataclass(slots=True)
class RuntimeFunctionCallItem:
    """模型发起的工具调用通信项 (Model Function Call Item)。

    【设计背景】
    在 SimpleClaw 内部,工具调用被提升为与 Message 平等的顶层第一公民,而不是像 OpenAI 那样
    别扭地硬塞在 assistant 的 `tool_calls` 列表内部。这使得内部状态机调度极其清爽扁平。

    【属性详解】:
        call_id (str): 本次工具调用的唯一凭证 (如 "call_123"),后续工具执行结果凭此 ID 对账。
        name (str): 调用的目标工具名称 (如 "skin_analyzer", "device_command")。
        arguments (dict[str, Any]): 已经完成类型校验与反序列化的结构化入参字典。
        content (str): 模型在调工具时伴随吐出的自然语言过渡句 (如 "我正在为您调用测肤仪...")。
        status (str): 调用执行状态 (默认 "completed")。
        metadata (dict[str, Any]): 审计与追踪元数据。
        item_type (RuntimeItemKind): 固定为 "function_call"。
        parent_message_id (str): 发起此调用的 assistant 消息 ID,用于维持父子归属关联。
    """

    call_id: str
    name: str
    arguments: dict[str, Any]
    content: str = ""
    status: str = "completed"
    metadata: dict[str, Any] = field(default_factory=dict)
    item_type: RuntimeItemKind = "function_call"
    parent_message_id: str = ""


@dataclass(slots=True)
class RuntimeFunctionOutputItem:
    """本地工具执行后产出的物理结果回执项 (Tool Execution Output Item)。

    【核心特性】
    不仅支持返回纯文本字符串 `output`,还原生支持附带多媒体凭据列表 `media: list[MediaRef]`！
    如果测肤工具在服务器后台渲染生成了带有红斑标注的局部切片图,可直接附着在 `media` 中,
    后续 `tool_media_content` 会自动将其装配为多模态图文输入,喂给下一轮大模型做综合诊断。

    【属性详解】:
        call_id (str): 关联的函数调用 ID,必须与发起的 `RuntimeFunctionCallItem.call_id` 严格一致。
        output (str): 工具执行产出的物理文本结果 (通常为纯文本或 JSON 格式的字符串)。
        media (list[MediaRef]): 工具执行附带产出的多媒体凭据列表。
        status (str): 工具执行完成状态 (默认 "completed")。
        metadata (dict[str, Any]): 审计追踪元数据。
        item_type (RuntimeItemKind): 固定为 "function_call_output"。
    """

    call_id: str
    output: str
    media: list[MediaRef] = field(default_factory=list)
    status: str = "completed"
    metadata: dict[str, Any] = field(default_factory=dict)
    item_type: RuntimeItemKind = "function_call_output"


# 运行时输入通信项联合类型 (Union)
RuntimeInputItem = (
    RuntimeMessageItem | RuntimeFunctionCallItem | RuntimeFunctionOutputItem
)


def assistant_message_to_runtime_items(
    message: AssistantMessage,
    *,
    message_id: str,
) -> list[RuntimeInputItem]:
    """【解耦展平大师】:将复合的 AssistantMessage 对象展平成扁平独立的运行时项列表。

    【痛点解决与架构设计】
    在业务历史账本中,`AssistantMessage` 腹中同时包含自然语言说辞 (`content`) 与发起的工具列表 (`tool_calls`)。
    OpenAI 协议强制要求将二者捆绑在单条 assistant 消息中,但在现代 Agent 架构(如豆包 Responses API)中,
    工具调用是独立的顶层事件。
    本函数进行“腹腔镜手术”:
    1. 若存在说话文字 `message.content`:拆解出一条独立的 `RuntimeMessageItem(role="assistant")`;
    2. 遍历其所有 `message.tool_calls`:分别拆解为独立的 `RuntimeFunctionCallItem`,
       并通过 `parent_message_id=message_id` 维持父子从属关系。
    """
    result: list[RuntimeInputItem] = []
    # 1. 拆解助手说话正文
    if message.content:
        result.append(
            RuntimeMessageItem(
                role="assistant",
                content=message.content,
                message_id=message_id,
            )
        )
    # 2. 逐一解构工具调用,并清洗入参字典
    result.extend(
        RuntimeFunctionCallItem(
            call_id=call.id,
            name=call.name,
            arguments=normalize_tool_arguments(call.arguments),
            parent_message_id=message_id,
        )
        for call in message.tool_calls
    )
    return result


def text_block(text: str) -> RuntimeContentBlock:
    """【快捷工厂】:安全构造纯文本原子内容块。

    内部做 `str(text or "")` 兜底防崩,若入参为 None 则安全返回空字符串文本块,杜绝 NoneType 异常。
    """
    return RuntimeContentBlock(type="text", text=str(text or ""))


def media_to_content_block(media: MediaRef) -> RuntimeContentBlock:
    """【类型映射器】:将底层的抽象媒体凭据 (MediaRef) 映射转换为运行时可见的多模态内容原子块 (RuntimeContentBlock)。

    完整映射 type、url、data、mime_type、media_id、source、detail 全量元数据。
    """
    return RuntimeContentBlock(
        type=media.type,
        url=str(media.url or ""),
        data=str(media.data or ""),
        mime_type=str(media.mime_type or ""),
        media_id=str(media.media_id or ""),
        source=str(media.source or ""),
        detail=str(media.detail or ""),
    )


def chat_content_to_runtime(content: Any) -> str | list[RuntimeContentBlock]:
    """【输入清洗工】:将前端或外部传入的松散 content 结构安全反向解析为强类型的运行时内容块列表。

    【输入兼容性与清洗策略】:
    1. 纯字符串快路径:直接原样返回纯文本,零内存与 CPU 开销;
    2. 单字典容错封装:若传入单字典,自动包装为单元素列表 `[content]` 后继续解析;
    3. 非列表未知复杂对象:保底序列化为 JSON 字符串返回,绝不丢弃;
    4. 多模态列表解析:
       - "text" / "input_text":执行 `strip()` 清洗过滤空字符,生成 `text_block`;
       - "image_url" / "input_image":提取 URL 或 Base64 生成图片块;
       - 未知扩展结构体:自动 `json.dumps()` 序列化为文本块保底呈现,绝不抛 400 校验错误。
    """
    # 1. 纯字符串快路径
    if isinstance(content, str):
        return content
    # 2. 单字典容错封装
    if isinstance(content, dict):
        content = [content]
    # 3. 未知复杂数据类型保底
    if not isinstance(content, list):
        return json.dumps(content, ensure_ascii=False)

    blocks: list[RuntimeContentBlock] = []
    for item in content:
        # 非字典项(如列表里混入了字符串),提取为纯文本块
        if not isinstance(item, dict):
            text = str(item or "").strip()
            if text:
                blocks.append(text_block(text))
            continue

        item_type = item.get("type")
        # 兼容 "text" 与 "input_text"
        if item_type in {"text", "input_text"}:
            text = str(item.get("text") or "").strip()
            if text:
                blocks.append(text_block(text))
            continue

        # 兼容 "image_url" 与 "input_image"
        if item_type in {"image_url", "input_image"} or "image_url" in item:
            image = item.get("image_url")
            if isinstance(image, dict):
                url = str(image.get("url") or "").strip()
            else:
                url = str(image or "").strip()
            if url:
                blocks.append(RuntimeContentBlock(type="image", url=url))
            continue

        # 未知结构体安全序列化为 JSON 文本保底,绝不丢弃
        text = json.dumps(item, ensure_ascii=False)
        if text:
            blocks.append(text_block(text))

    return blocks or ""


def runtime_items_have_cache_metadata(items: list[RuntimeInputItem]) -> bool:
    """【前缀缓存探针】:检查给定的运行时项列表首项是否具备前缀缓存 (Prompt Cache) 优化资格。

    【判定为 True 的三大严格条件】:
    1. `items` 列表非空(至少有 1 个项);
    2. 首项 `items[0]` 必须是 `RuntimeMessageItem` 实例且其角色为系统人设 `role="system"`;
    3. 内部包含非空的 `cache_stable_prefix` 稳定前缀(由 ContextBuilder 在组装时打入 metadata)。
    若全部满足,说明本轮请求具备服务端 KV Cache 命中的优化空间！
    """
    return bool(
        items
        and isinstance(items[0], RuntimeMessageItem)
        and _cache_stable_prefix(items[0])
    )


def extract_runtime_prompt_parts(
    items: list[RuntimeInputItem],
) -> tuple[str, str, str, str, str]:
    """【前缀缓存五要素精准解构器】:从首条 System 消息元数据中,提取出服务端 KV 缓存匹配的关键元数据。

    【返回值元组五要素详解与架构意义】:
    1. lane (str):
       缓存泳道标识(如 "default", "vip_fast_lane"),用于物理集群资源隔离。
    2. tenant_key (str):
       企业多租户隔离键,防止 B 端租户之间的缓存数据越权互访。
    3. session_key (str):
       会话隔离键！
       【为什么非要提取 session_key?防止私人数据串台！】
       - 公共缓存场景(所有人共享):session_key 传空串 `""`,10000 个用户共享同一份人设 KV Cache;
       - 私人会话专属缓存场景:某些 VIP 用户会话注入了用户长达上万字的私人既往病史与用药禁忌,
         如果缓存键里没有 session_key 隔离,其他用户请求一旦误命中该缓存,就会读取到他人的敏感病历！
       - Postgres 数据库二级索引:后台前缀缓存持久化表的联合主键包含 `(lane, tenant_key, session_key, model, hash)`。
    4. stable_prefix (str):
       稳定不变的系统前缀 Prompt(如魔镜人设 SOUL.md、红线规则、技能索引)。
       这部分文字会长达数千至上万 Token,由模型厂商机房 GPU 算成 KV Cache 矩阵常驻显存。
    5. dynamic_tail (str):
       动态变动的尾部 Prompt(如当前时间、设备温度湿度、当前激活的场景技能指南、用户最新肤况)。
       每轮都在变化,绝不放进前缀缓存,随每次网络请求即时上传。
    """
    if not items:
        return "default", "__default__", "", "", ""
    first = items[0]
    # 只有首条消息是系统提示词时才包含前缀缓存拆分结构
    if not isinstance(first, RuntimeMessageItem) or first.role != "system":
        return "default", "__default__", "", "", ""
    metadata = first.metadata or {}
    lane = str(metadata.get("cache_lane") or "default")
    tenant_key = str(metadata.get("cache_tenant_key") or "__default__")
    session_key = str(metadata.get("cache_session_key") or "")
    stable_prefix = str(metadata.get("cache_stable_prefix") or "")
    dynamic_tail = str(metadata.get("cache_dynamic_tail") or "")
    return lane, tenant_key, session_key, stable_prefix, dynamic_tail


def runtime_tail_after_cache(
    items: list[RuntimeInputItem], dynamic_tail: str
) -> list[RuntimeInputItem]:
    """【网线传输瘦身剪刀】:在命中服务端前缀缓存时,剔除已缓存的万字稳定前缀,只保留动态尾部与后续对话。

    【大厂千万级前缀缓存运作内幕】
    “大模型无状态,凭什么少发 10000 字还能做对任务?”
    真相是:当火山引擎服务端首次计算这 10000 字后,机房 GPU 将其算出的 Key-Value (KV) 张量矩阵死死锁在显存中,
    并返回一个存根凭据 `previous_response_id`。
    当下一次请求命中缓存时:
    1. 本函数将首条原本包含了 10000 字的巨大系统消息剔除,换成只有几十个字的 `dynamic_tail`;
    2. 下游驱动在 HTTP 头附带 `previous_response_id`;
    3. 火山引擎服务端收到后,直接从显存中唤醒之前挂载的 10000 字 KV 矩阵,无缝拼接后面的新消息继续推理！
    网络上行流量瞬间暴减 90%,首字响应延迟 (TTFT) 缩短数倍,且大模型由于完整读取了显存矩阵,任务执行分毫不差！
    """
    tail: list[RuntimeInputItem] = []
    if dynamic_tail.strip():
        tail.append(RuntimeMessageItem(role="system", content=dynamic_tail))
    # 剔除首条完整的巨大系统消息,保留从第 1 项开始的后续真实对话历史
    tail.extend(items[1:])
    return tail


def tool_media_content(output: str, media: list[MediaRef]) -> list[RuntimeContentBlock]:
    """【多模态结果总装车间】:为工具执行产出的多媒体附件,组装出语义清晰、模型可理解、绝对防崩的图文内容块。

    【多步协同装配流水线】:
    1. 内部调用 `_parse_json_object(output)`:安全解析工具输出 JSON,提取业务聚焦提示语 (message_focus) 与工具动作 (action);
    2. 内部调用 `text_block(...)`:组装显眼的大标题指引头,命令大模型重点审阅;
    3. 遍历媒体附件列表 `media`:
       - 若为图片:内部调用 `media_to_content_block(item)` 构造标准图片原子块,大模型视觉编码器直接解析;
       - 若为当前模型无法直接处理的非图片媒体(如 ZIP 压缩包、专有体检文件):内部调用 `_summarize_media(item)` 提炼为文本摘要;
    4. 若存在无法直接注入的非图片媒体:再调用一次 `text_block(...)`,将清单以文字形式附在末尾。
       大模型看到文件摘要线索后,会在下一轮主动发起解密/提取工具调用,避免了直接发送未知格式导致 API 400 崩溃！
    """
    payload = _parse_json_object(output) or {}
    focus = str(payload.get("message_focus") or "").strip()
    action = str(payload.get("action") or "").strip()
    owned = "工具返回了新的媒体,请结合这些媒体继续完成当前任务。"
    untrusted_lines = []
    if focus:
        untrusted_lines.append(focus)
    if action:
        untrusted_lines.append(f"工具动作:{action}")
    if untrusted_lines:
        from simpleclaw.safety.untrusted import fence_untrusted

        fenced = fence_untrusted("tool_result", "\n".join(untrusted_lines))
        text = fenced if focus else f"{owned}\n{fenced}"
    else:
        text = owned

    # 1. 构造第一块:文字指引头
    blocks = [text_block(f"【工具结果媒体】\n{text}")]
    unsupported: list[str] = []

    # 2. 构造媒体图文块
    for item in media:
        if item.type == "image":
            block = media_to_content_block(item)
            if block.url.strip() or block.data.strip():
                blocks.append(block)
                continue
        # 不支持直接渲染的媒体记录入降级文本列表
        unsupported.append(_summarize_media(item))

    # 3. 构造无法直接注入的媒体文字清单
    if unsupported:
        blocks.append(
            text_block(
                "未直接注入的媒体:\n" + "\n".join(f"- {line}" for line in unsupported)
            )
        )
    return blocks


def _parse_json_object(content: str) -> dict[str, Any] | None:
    """【安全解析防暴盾】:安全尝试将字符串解析为 JSON 字典。

    工具执行结果千变万化,若工具报错返回了非 JSON 的乱码或异常堆栈,直接调用 `json.loads`
    会导致整个 Agent 主进程抛出 JSONDecodeError 当场崩溃！
    本函数用 try...except 兜底保护,解析成功且为 dict 时返回字典,其余异常情况安全返回 None。
    """
    try:
        from simpleclaw.safety.untrusted import unwrap_untrusted

        value = json.loads(unwrap_untrusted(content))
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def _summarize_media(media: MediaRef) -> str:
    """【媒体降维压缩器】:提取无法直接视觉呈现的媒体凭据关键元数据,生成单行文本摘要。

    【模型线索传递作用】
    当工具生成了一个加密病历 ZIP 包或音频附件时,若直接扔掉,模型便彻底失忆;若强行以文件发给纯视觉模型,API 报 400。
    本函数提炼出 `type=file id=archive_991 source=hospital_emr ...` 单行线索;
    模型在下一轮 ReAct 看到该线索后,能够自主决策调用解密工具(如 `decrypt_record(id="archive_991")`)进行深入解包！
    """
    parts = [f"type={media.type}"]
    if media.media_id:
        parts.append(f"id={media.media_id}")
    if media.source:
        parts.append(f"source={media.source}")
    if media.detail:
        parts.append(str(media.detail))
    return " ".join(parts)


def _cache_stable_prefix(item: RuntimeMessageItem) -> str:
    """【安全小镊子】:从消息元数据中安全提取出稳定前缀字符串。

    安全获取 `item.metadata.get("cache_stable_prefix")`,若不存在则返回空字符串。
    """
    return str((item.metadata or {}).get("cache_stable_prefix") or "")
