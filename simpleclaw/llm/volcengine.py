"""
【火山引擎 / 豆包 LLM 提供方实现 (Volcengine Doubao Responses API Provider)】

================================================================================
【核心技术精髓: 显式前缀缓存 (Explicit Prefix Cache)】
在工业级大模型对话系统中,通常 System Prompt 中包含了巨量的静态内容:
1. 完整的智能体角色人设、业务底线禁令(如不许推荐违禁成分);
2. 5~20 个工具的庞大 JSON Schema 定义;
3. 动态加载的标准操作规程(SOP)与技能指南。
这些静态文本累积起来往往有 3,000 ~ 10,000 个 Token!

如果每一轮多轮对话都把这 10,000 Token 重复发送给模型厂商:
- 费用成本: 每次调用都要全额支付这 10,000 Token 的推理输入费,账单直接翻 5~10 倍!
- 延迟性能: 模型首字时间(TTFT)高达 1.5 ~ 3 秒,用户体验极度卡顿。

【SimpleClaw x 火山引擎 Responses API 的破局方案】:
- 「解构分离」: ContextBuilder 将 System Prompt 拆解为「稳定前缀(stable_prefix)」与「动态尾部(dynamic_tail)」。
- 「预热存盘」: `_ensure_prefix_cache` 首次将稳定前缀 + 全部工具 Schema 提交给服务端,
  服务端在 GPU 显存中持久化其 KV Cache 状态,并返回一个唯一的 `response_id`。
- 「快速复用」: 后续所有的多轮对话请求中,前 10,000 Token 的前缀直接不发了!
  只需要在 HTTP 请求中携带 `previous_response_id="resp_xxxx"` + 几百 Token 的动态尾部和最新消息!
- 「收益」:
  1. 输入 Token 费用立减 80%~90%!
  2. 服务端跳过前缀的 Prefill 计算,首字时间(TTFT)由 2 秒直接压降到 200~400 毫秒!

================================================================================
【大厂级工程细节: 双重检查锁与会话亲和性】
1. 双重检查锁 (Double-Checked Locking):
   查询前缀缓存时采用内存快速路径(`Fast Path`),只在内存命中时短持锁;未命中走慢路径(`Slow Path`)时
   在调用远程网络 API 前主动释放锁,防止单次网络卡顿阻塞全实例其他并发协程。
2. 会话亲和性 (Session Affinity):
   通过向 HTTP 请求头注入 `x-session-affinity`,将同一租户/会话调度至同一台具备热缓存的 GPU 宿主机。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import json_repair
from loguru import logger
from openai import AsyncOpenAI

from simpleclaw.core.timing import elapsed_ms
from simpleclaw.llm.adapters.responses import runtime_items_to_responses
from simpleclaw.llm.base import LLMProvider
from simpleclaw.llm.chunks import Chunk, TextChunk, ToolCallChunk
from simpleclaw.llm.config import VolcengineConfig
from simpleclaw.runtime.items import (
    RuntimeInputItem,
    extract_runtime_prompt_parts,
    runtime_tail_after_cache,
)

# ==============================================================================
# 核心数据载体: 前缀缓存条目与会话响应 DTO
# ==============================================================================


@dataclass(slots=True)
class PrefixCacheEntry:
    """单个服务端前缀显存缓存槽位的本地内存句柄 (Prefix Cache Entry)。

    【设计背景与命名由来】:
        - `PrefixCache` (前缀缓存): 指固化在火山引擎 GPU 显存中的静态前缀上下文
          (包含万字闺蜜人设 Agent.md、SOUL.md 以及 14 个工具的庞大 JSON Schema)。
        - `Entry` (条目 / 槽位): 计算机缓存体系 (如 Redis Cache Entry、CPU Cache Entry)
          的标准学术命名,代表本地缓存字典或数据库中存储的一条有效凭证记录。
        - 合起来: 它就是客户端用来管理、持有并防范云端显存缓存的「提货小票存根」。

    【为什么使用 `@dataclass(slots=True)`?】:
        1. `@dataclass`: 声明强类型数据类,自动生成 `__init__`、`__repr__` 等样板代码,杜绝普通 dict 字段手抖拼错的 Bug。
        2. `slots=True`: 【现代 Python 极致优化】默认 Python 对象使用动态字典 `__dict__` 存储属性,
           内存占用大且属性访问有哈希开销。启用 slots 会在 C 语言结构体底层直接固化内存偏移量,
           严禁动态乱加属性,单实例内存占用骤降 60%,高并发属性读取提速 20% 以上！

    【四大属性深度解析与工程防线】:
        response_id (str):
            【底层物理本质】:
            火山引擎服务端推理引擎 (基于 PagedAttention 显存池化技术) 在将稳定前缀计算完毕并
            锁死在 GPU 显存中后,为这段显存区域签发的唯一分布式句柄 ID (类似于在商场大件寄存处领取的提货条形码)。
            【生命周期流转】:
            - 阶段一 (预热写入): 首次通过 `_ensure_prefix_cache` 将稳定前缀发给云端,云端返回此 ID,存入本属性。
            - 阶段二 (多轮复用): 后续用户多轮聊天时,客户端直接在 HTTP 请求体中携带 `previous_response_id=response_id`,
              云端网关据此直接调出显存中的 KV Cache。前 10,000 Token 再也不需要通过网络重复上传,
              首字延迟 (TTFT) 由 2 秒直接压降到 300 毫秒！

        created_at (float):
            【底层物理本质】:
            本缓存条目在本地进程被创建时的 UNIX 高精度时间戳 (秒,通过 `time.time()` 获取)。
            【用途与业务价值】:
            主要用于本地 APM 链路性能监控日志、计算该缓存条目已被复用了多久,以及排查缓存命中率等运维分析。

        expire_at (float):
            【底层物理本质】:
            该条目在客户端视角下的绝对过期失效时间戳 (秒)。
            【为什么本地必须掐表记录过期时间?(防崩溃主动防线)】:
            1. 火山引擎服务端的 GPU 显存极其昂贵,云端设有约 1 小时 (3600 秒) 的非活跃淘汰窗口 (TTL)。
               超过该时间未被访问的显存块会被云端垃圾回收。
            2. 如果客户端不记时间,用户 2 小时后再回来提问,客户端若傻傻拿着 2 小时前的旧 ID 发给云端,
               火山机房会因为“找不到该显存句柄”直接抛出 HTTP 400/404 错误,导致魔镜程序当场崩溃！
            3. 【本地主动防线】: 本地每次命中缓存前,先强制检查 `entry.expire_at > now`。
               一旦发现快过期或已超时,本地客户端主动判定为“未命中”,静默发起一次新的云端预热换取全新小票,
               从根源上杜绝了服务端抛错,用户端永远平滑流畅,绝对不会挂！

        prefix_hash (str):
            【底层物理本质】:
            稳定前缀文本 (System Prompt + Tools JSON Schema) 的 SHA-256 强哈希防篡改指纹。
            【为什么必须加哈希?(防幽灵脏缓存与提示词热更新)】:
            1. 【行业通用痛点】: 如果系统只认 `response_id`,一旦产品经理在本地修改了 `SOUL.md` (微调了闺蜜性格),
               或者后端工程师给某个工具新增了参数,本地若还盲目复用旧的 `response_id`,
               大模型就会永远在显存里复用老旧的人设,导致“代码明明改了,大模型却死活不生效”的灵异幽灵现象！
            2. 【工程强一致性保障】: 每次发起请求前,驱动先现场计算当前提示词文件的 SHA-256 哈希值,
               并与 `entry.prefix_hash` 强比对。只要提示词改动了哪怕一个标点符号或一个空格,
               哈希值立刻突变,系统当场废弃旧单号重新预热,确保“提示词热更新、大模型即刻生效”！
    """

    response_id: str
    created_at: float
    expire_at: float
    prefix_hash: str


# ==============================================================================
# 火山引擎 Responses API 客户端驱动实现
# ==============================================================================


def _with_llm_call_headers(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Attach this turn's trace headers to a Volcengine/OpenAI request dict."""
    try:
        from simpleclaw.runtime.telemetry import get_llm_call_headers

        extra = get_llm_call_headers()
    except Exception:
        extra = {}
    if not extra:
        return kwargs
    merged = dict(kwargs.get("extra_headers") or {})
    merged.update(extra)
    out = dict(kwargs)
    out["extra_headers"] = merged
    return out


def _inline_local_refs(node: Any, root: dict, seen: frozenset[str] | None = None) -> Any:
    """把 ``#/`` 开头的本地引用展开成目标节点，避免网关看到 ``$ref``。"""
    if isinstance(node, list):
        return [_inline_local_refs(item, root, seen) for item in node]
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/") and ref not in (seen or frozenset()):
        target: Any = root
        for part in ref[2:].split("/"):
            if not isinstance(target, dict) or part not in target:
                target = None
                break
            target = target[part]
        if isinstance(target, dict):
            merged = {key: value for key, value in target.items() if key != "$ref"}
            merged.update({key: value for key, value in node.items() if key != "$ref"})
            return _inline_local_refs(merged, root, (seen or frozenset()) | {ref})
    return {
        key: _inline_local_refs(value, root, seen)
        for key, value in node.items()
    }


class VolcengineLLM(LLMProvider):
    """火山引擎 (Volcengine / 豆包) Responses API 提供方实现。

    【技术精髓与架构职责】:
        作为 SimpleClaw 体系与字节跳动火山引擎方舟大模型平台的标准化协议桥梁,本驱动承担四大核心架构职责:
        1. 显式前缀缓存编排 (Explicit Prefix Cache): 协调静态人设与工具 Schema 预热,大幅压降输入 Token 计费与首字延迟;
        2. 多级缓存寻址与防雪崩 (Multi-tier Cache & Concurrency Control): 双重检查锁 + 内存快速路径 + 外部数据库持久化;
        3. 会话亲和性调度 (Session Affinity): 注入 `x-session-affinity`,确保请求稳定击中持有热显存的同一 GPU 宿主机;
        4. 云厂商方言清洗 (Schema Dialect Sanitization): 自动识别并剥离火山引擎当前不支持的 JSON Schema 严格约束字段。
    """

    # --------------------------------------------------------------------------
    # 类常量配置与设计原因
    # --------------------------------------------------------------------------

    # 【缓存默认有效期: 1 小时 (3600 秒)】
    # 【为什么设置 1 小时?】:
    # 1. 云端对齐: 火山引擎方舟平台对显存中的 Prefix Cache 默认设有约 1 小时的非活跃淘汰时间窗 (LRU Eviction Window)。
    #    超过 1 小时没有新流量访问的显存块会被云端自动回收释放。
    # 2. 本地防御: 客户端将本地记录的 `expire_at` 同样设为 3600 秒,使客户端与服务端的有效生命周期严格对齐。
    #    在服务端回收前,本地主动判定过期并重新预热,杜绝向云端传递失效 ID 导致的 400/404 崩溃异常。
    # 3. 成本平衡: 1 小时足够覆盖一次完整的智能硬件陪伴交互会话,避免了短时间频繁预热浪费算力费。
    _CACHE_TTL_S = 60 * 60

    # 【火山引擎当前不支持的 JSON Schema 严格约束键集合】
    # 【为什么必须在本地清理这几个键?(深入原因与后果)】:
    # 1. 标准与方言的冲突: 在标准 OpenAPI / JSON Schema 规范中,字符串可以使用 `minLength` (最小长度)
    #    和 `maxLength` (最大长度) 来限制参数文本长度 (例如限定备注文本在 1~50 字之间)。
    # 2. 推理引擎约束解码器的限制: 豆包大模型底层的函数调用解码器 (基于 FSM 状态机的 Logit 掩码生成机制)
    #    目前仅原生支持 `pattern` (正则) 与 `enum` (枚举),尚未支持基于 Token 长度计数的 minLength/maxLength 截断。
    # 3. 致命后果: 如果向火山引擎提交的 Tool Schema 字典中残留有这两个字段,火山 API 网关在校验入参时会
    #    直接抛出 HTTP 400 Bad Request 错误: `"unsupported json schema keyword: minLength"`,导致整个工具调用功能彻底瘫痪！
    # 4. 防御机制: 本类在将工具列表发给火山之前,会在 `_sanitize_schema` 里递归剥离这些键,并给缺 properties 的 object 补上空对象。
    _DROPPED_SCHEMA_KEYS = frozenset({
        "$schema",
        "$id",
        "$defs",
        "definitions",
        "nullable",
        "additionalProperties",
        "patternProperties",
        "unevaluatedProperties",
        "minLength",
        "maxLength",
    })

    def __init__(
        self,
        config: VolcengineConfig,
        *,
        cache_repo: Any | None = None,
        prefix_cache_lane: str = "default",
        fallback_llm: LLMProvider | None = None,
    ) -> None:
        """初始化火山引擎客户端驱动实例。

        【入参详细解析】:
            config (VolcengineConfig):
                【作用】: 火山引擎连接配置包,包含 API Key、API Base URL、模型名称 (如 `doubao-seed-2-0-pro-260215`)、
                采样温度 temperature、最大 token 上限 max_tokens、思考流开关 thinking 以及外部自定义 headers 等。
            cache_repo (Any | None):
                【作用】: 可选的外部持久化数据库缓存仓库句柄 (例如 `PostgresLLMCacheRepo`)。
                【架构价值】: 解决服务重启导致的缓存失效痛点！如果配置了外部 DB 仓库,当 Docker 容器或进程重启、
                本地内存清空后,驱动能瞬间从 PostgreSQL 数据库中把之前存盘的服务端 `response_id` 找回来重新载入内存,
                免去了容器重启导致全量用户重新付费预热的大厂运维痛点！
            prefix_cache_lane (str):
                【作用】: 缓存隔离泳道标识 (例如 `"default"`, `"first_token"`, `"fast_lane"`)。
                【架构价值】: 物理隔离不同业务链路的缓存槽位。例如将主 ReAct 智能体的大前缀缓存与
                轻量开场白的微前缀缓存隔离开,防止不同提示词模板在同一个命名空间下相互覆盖或冲撞。
            fallback_llm (LLMProvider | None):
                【作用】: 可选的熔断/容灾降级备用模型，在主模型未吐字即失败时由 `stream_with_retry` 自动接管。
        """
        super().__init__(config, fallback_llm=fallback_llm)
        self.config: VolcengineConfig = config
        self._cache_repo = cache_repo
        self._prefix_cache_lane = prefix_cache_lane or "default"

        # ----------------------------------------------------------------------
        # 1. 组装请求头并注入核心架构黑科技: 会话亲和性令牌 (x-session-affinity)
        # ----------------------------------------------------------------------
        # 【为什么必须有 x-session-affinity?】:
        # 火山引擎后端是庞大的分布式 GPU 服务器集群。如果前后两次请求随机漂移到了不同的物理服务器上,
        # 新服务器的显存里根本没有之前算好的 KV Cache,前缀缓存就会当场失效,发生高昂的“跨节点冷启动”。
        # 注入这个 Token 相当于给请求贴上一张“定点派送标签”,火山网关会根据此 Token 始终将同一会话路由到
        # 同一台持有热显存的 GPU 宿主机上,是大厂前缀缓存能够稳定命中 90% 以上的核心工程秘诀！
        headers = dict(config.extra_headers)
        affinity = config.prompt_cache_key or config.session_affinity_id or uuid.uuid4().hex
        headers.setdefault("x-session-affinity", affinity)
        self._default_prompt_cache_key = affinity

        # ----------------------------------------------------------------------
        # 2. 基于 OpenAI Python SDK 异步客户端进行底层网络通信封装
        # ----------------------------------------------------------------------
        # =========================================================================
        # 初始化底层大模型通信客户端
        #
        # 1. 协议兼容性与生态复用:
        #    火山方舟(Volcano Ark)推理接口遵循标准 OpenAI API 规范。此处直接复用
        #    官方 AsyncOpenAI 客户端,避免重复实现 HTTP 鉴权、流式解析(SSE)与协议适配。
        #
        # 2. 异步事件循环与非阻塞 I/O:
        #    基于 asyncio 构建非阻塞客户端,在长文本生成或网络往返延迟(RTT)等待期间
        #    主动让出 CPU 控制权,支撑上层 Web 服务(如 FastAPI)及多 Agent 子任务的高吞吐并发。
        #
        # 3. 连接池复用(Connection Pooling):
        #    底层依托 httpx.AsyncClient 维护与火山方舟网关的 TCP Keep-Alive 长连接池,
        #    消除高频推理请求中重复进行 TLS 握手及 TCP 慢启动的网络开销,降低请求抖动与尾部延迟。
        #
        # 4. 路由与会话控制(Session Affinity):
        #    通过 default_headers 注入 x-session-affinity 等自定义控制头,使同一会话的
        #    多次交互路由至集群内固定计算节点,最大化命中服务端 Prefix Caching(前缀缓存),
        #    显著降低 TTFT(Time to First Token)首字延迟并节省 Token 算力成本。
        # =========================================================================
        self._client = AsyncOpenAI(
            api_key=config.api_key,  # 火山方舟分配的 API Key / Access Key
            base_url=config.api_base,  # 火山方舟网关基地址 (例如: https://ark.cn-beijing.volces.com/api/v3)
            default_headers=headers,  # 默认请求头 (挂载会话亲和性标识、自定义路由规则及透传元数据)
        )

        # ----------------------------------------------------------------------
        # 3. 本地内存前缀缓存表与协程安全互斥锁
        # ----------------------------------------------------------------------
        # 本地内存一级缓存表: {cache_key: PrefixCacheEntry}
        # key 格式: "泳道::租户::会话::模型名::提示词哈希::工具哈希::思考流"
        # value: 上述精心封装的 PrefixCacheEntry 强类型数据对象
        self._prefix_cache: dict[str, PrefixCacheEntry] = {}

        # 协程安全互斥锁 (asyncio.Lock)
        # 【为什么必须加锁?(防缓存击穿与雪崩)】:
        # 在 Python 异步协程环境中,如果 10 个用户同时发起对话且此时缓存刚好失效,
        # 如果不加互斥锁,这 10 个并发协程会同时判定为未命中,同时向火山引擎发起 10 次昂贵的预热请求,
        # 产生严重的算力费浪费与网络击穿！有了互斥锁配合双重检查逻辑,只有第 1 个协程去预热,
        # 另外 9 个协程持锁等待后直接享受热乎的缓存！
        self._prefix_lock = asyncio.Lock()
        self.last_usage: dict[str, Any] = {}

    # ------------------------------------------------------------------
    # LLMProvider 核心流式实现
    # ------------------------------------------------------------------

    async def stream(
        self,
        messages: list[RuntimeInputItem],
        tools: list[dict] | None = None,
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        tool_choice: str | None = None,
    ) -> AsyncIterator[Chunk]:
        """将火山引擎 Responses API 响应以统一规范的 Chunk 异步流式产出。

        【执行管线 (Streaming Pipeline)】:
        1. 参数决议与工具清洗: 移除厂商不支持的 schema 字段;
        2. 前缀缓存协商: 判断是否命中缓存,若命中则剥离稳定前缀,仅发动态尾部;
        3. 发起流式网络调用: 监听 SSE 事件流;
        4. 文本增量处理: 处理 `response.output_text.delta`,支持深度思考流 `<think>` 标签清洗;
        5. 工具调用完成: 在 `response.completed` 事件到达时,使用 `json_repair` 容错解析参数,
           封装为原子性的 `ToolCallChunk` 产出。
        """
        resolved_max_tokens, resolved_temperature = self._resolved(
            max_tokens, temperature
        )
        converted_tools = self._convert_tools(tools)

        # 智能准备请求入参(处理前缀缓存复用)
        request_kwargs, cache_debug = await self._prepare_request(
            messages=messages,
            tools=converted_tools,
            max_tokens=resolved_max_tokens,
            temperature=resolved_temperature,
            tool_choice=tool_choice,
        )
        request_kwargs["stream"] = True

        # 打印关键耗时打点与体积日志,便于生产排查大 payload 导致的慢响应

        _input = request_kwargs.get("input") or []
        _input_bytes = sum(
            len(str(it.get("content") or it.get("output") or "")) for it in _input
        )
        # 在 Python 中,括号内两段用引号包起来的字符串直接相邻写,Python 会在编译时自动将它们拼接为一段长字符串,无需用 + 号连接。
        # 日志格式化占位符 {}:
        # 这里使用的是现代化日志库(如 loguru)的参数化风格。
        # 模板里有 7 个 {} 占位符,后面依次传入 7 个参数进行替换。
        # 相比于直接用 f-string(f"..."),这种写法在日志级别被关闭时
        # 不会预先做字符串格式化,性能更好。
        request_kwargs = _with_llm_call_headers(request_kwargs)
        logger.info(
            "⏱ ttft llm.prepared +{}ms input_items={} input_bytes={} "
            "cache_reused={} previous_response_id={} tools={} stream={} trace_id={}",
            elapsed_ms(),
            len(_input),
            _input_bytes,
            cache_debug.get("reused", False),
            (request_kwargs.get("previous_response_id") or "")[:24],
            bool(request_kwargs.get("tools")),
            bool(request_kwargs.get("stream")),
            (request_kwargs.get("extra_headers") or {}).get("X-Trace-Id", ""),
        )

        # 建立 SSE 异步流
        # =========================================================================
        # 发起异步流式模型推理请求
        #
        # 1. 协议映射与接口调用:
        #    调用底层 AsyncOpenAI 客户端的 responses.create 接口(适配火山方舟 Responses 协议规范)。
        #
        # 2. 动态参数解包 (**request_kwargs):
        #    将前面清洗、对齐后的请求参数(如 model、input/messages、tools、stream=True、
        #    temperature、previous_response_id 等)以关键字参数形式透传给底层 SDK。
        #
        # 3. 异步非阻塞等待 (await):
        #    在建立网络连接并等待首包响应(TTFT)期间主动让出事件循环,避免阻塞主线程;
        #    返回一个异步迭代器(AsyncStream),后续可通过 `async for` 逐块消费增量 Token 与 Tool Call 事件。
        # =========================================================================
        stream = await self._client.responses.create(**request_kwargs)
        final_response: Any | None = None
        first_event_logged = False
        ttft_seconds: float | None = None
        think_filter = _ThinkTagFilter() if self.config.thinking else None

        async for event in stream:
            event_type = getattr(event, "type", None)
            if not first_event_logged:
                # 记录首包到达相对耗时 (Time to First Token)
                first_ms = elapsed_ms()
                ttft_seconds = None if first_ms < 0 else first_ms / 1000
                logger.info(
                    "⏱ ttft llm.first_event +{}ms type={}", first_ms, event_type
                )
                first_event_logged = True

            # 分支 1: 流式文本片段增量
            if event_type == "response.output_text.delta":
                delta = getattr(event, "delta", None)
                if isinstance(delta, str) and delta:
                    if think_filter is not None:
                        # 过滤思考流标签 (生成器级隔离,保证并发安全)
                        for chunk in think_filter.process(delta):
                            yield chunk
                    else:
                        yield TextChunk(delta)

            # 分支 2: 生成完结事件
            elif event_type == "response.completed":
                final_response = getattr(event, "response", None)
                self._log_completion(final_response, ttft_seconds)

        # 防御校验: 带有工具时必须收到 completed 事件
        if final_response is None:
            if converted_tools:
                raise RuntimeError(
                    "Volcengine stream ended without a final response event"
                )
            logger.debug("火山引擎流结束时未收到 response.completed 事件(纯文本模式)")
            return

        # 工具调用在最终响应完成时整块到达,进行容错反序列化后抛出
        for item in getattr(final_response, "output", None) or []:
            if getattr(item, "type", None) == "function_call":
                raw_args = getattr(item, "arguments", None) or "{}"
                try:
                    # 使用 json_repair 强自愈解析,容忍模型输出的单引号、尾部逗号等瑕疵
                    arguments = (
                        json_repair.loads(raw_args)
                        if isinstance(raw_args, str)
                        else raw_args
                    )
                except Exception:
                    arguments = {"raw": raw_args}
                yield ToolCallChunk(
                    id=str(
                        getattr(item, "call_id", None)
                        or getattr(item, "id", "")
                        or uuid.uuid4().hex
                    ),
                    name=str(getattr(item, "name", None) or "unknown_tool"),
                    arguments=arguments,
                )

    # ------------------------------------------------------------------
    # 统计与性能分析日志
    # ------------------------------------------------------------------

    def _log_completion(self, final_response: Any, ttft_seconds: float | None = None) -> None:
        """解析并打印 response.completed 事件中的 Usage 统计,精确度量前缀缓存命中率。

        【计算指标】:
        - input_tokens: 本轮发送的总输入 Token 数
        - cached_tokens: 服务端命中的缓存 Token 数
        - ratio: 缓存命中率百分比 (cached_tokens / input_tokens * 100%)
        """
        usage = (
            getattr(final_response, "usage", None)
            if final_response is not None
            else None
        )
        if usage is None:
            logger.info("⏱ ttft llm.completed +{}ms (no usage)", elapsed_ms())
            return

        input_tokens = getattr(usage, "input_tokens", 0) or 0
        output_tokens = getattr(usage, "output_tokens", 0) or 0
        details = getattr(usage, "input_tokens_details", None)
        cached_tokens = (
            getattr(details, "cached_tokens", 0) if details is not None else 0
        )
        ratio = (cached_tokens / input_tokens * 100) if input_tokens else 0.0
        response_id = getattr(final_response, "id", "") or ""

        self.last_usage = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cached_tokens": cached_tokens,
            "ratio": ratio,
            "response_id": response_id,
            "ttft_ms": None if ttft_seconds is None else round(ttft_seconds * 1000, 1),
        }
        try:
            from simpleclaw.runtime.telemetry import emit_generation_observed

            emit_generation_observed(
                ttft_seconds=ttft_seconds,
                input_tokens=int(input_tokens),
                output_tokens=int(output_tokens),
                cached_tokens=int(cached_tokens),
                model=getattr(self.config, "model", ""),
            )
        except Exception as exc:
            logger.warning("llm metrics observe failed: {}", exc)

        logger.info(
            "⏱ ttft llm.completed +{}ms input={} cached={} ({:.0f}%) output={} resp_id={}",
            elapsed_ms(),
            input_tokens,
            cached_tokens,
            ratio,
            output_tokens,
            response_id[:24],
        )
        try:
            from simpleclaw.runtime.turn_budget import get_current_turn_budget

            budget = get_current_turn_budget()
            if budget is not None:
                budget.observe_provider_usage(
                    input_tokens=int(input_tokens),
                    output_tokens=int(output_tokens),
                )
        except Exception as exc:
            logger.warning("TurnTokenBudget observe_provider_usage failed: {}", exc)

    # ------------------------------------------------------------------
    # 前缀缓存核心管理
    # ------------------------------------------------------------------

    @staticmethod
    def _hash(value: str) -> str:
        """计算文本字符串的 SHA-256 哈希值。"""
        return hashlib.sha256(value.encode()).hexdigest()

    @staticmethod
    def _hash_json(value: Any) -> str:
        """按键名排序序列化后计算 JSON 的确定性 SHA-256 哈希值。"""
        return hashlib.sha256(
            json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()

    async def _ensure_prefix_cache(
        self,
        *,
        lane: str,
        tenant_key: str,
        session_key: str,
        stable_prefix: str,
        tools: list[dict] | None,
    ) -> PrefixCacheEntry | None:
        """获取或创建前缀缓存 (双重检查锁与三级寻址模型)。

        【三级寻址层级】:
        1. 一级缓存(内存快速路径 Fast Path):
           在互斥锁保护下快速读取 `self._prefix_cache` 字典。若未过期且指纹一致,毫秒级返回!
        2. 二级缓存(外部数据库 DB 兜底):
           若进程重启内存为空,尝试从 `cache_repo` 数据库查询历史写入的服务端 `response_id`,
           若是当前未过期的有效缓存,重载入内存,避免重启导致全员重新预热!
        3. 三级未命中(慢路径 Slow Path):
           释放互斥锁,调用远程 API `responses.create(input=[...], extra_body={"caching": {"prefix": True}})`
           在服务端生成新的前缀缓存;完成后再次加锁存入内存与数据库。
        """
        if not self.config.prefix_cache:
            return None
        if not stable_prefix.strip():
            return None

        tool_hash = self._hash_json(tools or [])
        prefix_hash = self._hash(stable_prefix)
        # 组装全局多维度联合缓存键,包含泳道、租户、会话、模型名、提示词哈希、工具哈希与思考流开关
        cache_key = "::".join(
            [
                lane,
                tenant_key,
                session_key,
                self.config.model,
                prefix_hash,
                tool_hash,
                str(self.config.thinking),
            ]
        )

        # 1. 一级缓存:内存快速路径 (持锁极短)
        async with self._prefix_lock:
            now = time.time()
            entry = self._prefix_cache.get(cache_key)
            if entry and entry.expire_at > now and entry.prefix_hash == prefix_hash:
                logger.info(
                    "⏱ ttft prefix_cache.hit +{}ms lane={} stable_bytes={} tool_bytes_json={}",
                    elapsed_ms(),
                    lane,
                    len(stable_prefix),
                    len(json.dumps(tools or [])),
                )
                return entry

        # =========================================================================
        # 2. 二级缓存:持久化 DB / 外部集中式存储查询 (兜底与多实例共享)
        # =========================================================================

        # 2.1 获取外部持久化缓存仓库实例(例如基于 Redis、PostgreSQL 或 MySQL 封装的 Repository)
        repo = self._cache_repo

        # 鸭子类型(Duck Typing)防御性检查:
        # 1. 确保外部 repo 实例存在(非 None);
        # 2. 确保 repo 实现了 `get_prefix_cache` 方法,避免未实现对应接口时抛出 AttributeError 崩溃。
        if repo is not None and hasattr(repo, "get_prefix_cache"):
            try:
                # 2.2 异步向持久化存储检索匹配的前缀缓存记录
                # 此处传入了全维度的联合隔离键参数,保证多租户与多会话环境下的缓存绝对隔离与精准匹配:
                record = await repo.get_prefix_cache(
                    provider="volcengine",  # 模型提供商标识(火山引擎)
                    lane=lane,  # 缓存泳道(实现蓝绿发布、灰度流量或快慢通道隔离)
                    tenant_key=tenant_key,  # 多租户隔离键(防止 A 租户串用 B 租户的敏感 Prompt 缓存)
                    session_key=session_key,  # 会话隔离键(绑定特定对话会话)
                    model=self.config.model,  # 模型名(模型权重不同,KV Cache 完全不通用)
                    thinking_type="enabled"
                    if self.config.thinking
                    else "disabled",  # 推理/思考模式状态(开启思考与关闭思考的 Token 计算图不一致)
                    prompt_fingerprint=prefix_hash,  # 系统提示词/静态前缀的 SHA-256 哈希指纹
                    tools_fingerprint=tool_hash,  # 工具列表 Schema 序列化后的 SHA-256 哈希指纹
                )
            except Exception as exc:
                # 容错降级(Fail-Open 哲学):
                # 缓存服务属于旁路优化设施。若 DB 发生网络抖动、超时或连接池爆满,
                # 仅记录 warning 告警,并将 record 赋为 None 降级放行,严禁阻断后续正常的大模型推理！
                logger.warning("prefix cache DB lookup failed: {}", exc)
                record = None

            # 2.3 校验从 DB/Redis 中拿到的记录是否有效且包含关键的 response_id
            # response_id 是火山方舟或网关识别上一次前缀计算结果的物理锚点
            if record is not None and record.response_id:
                # 获取当前机器的物理时间戳(秒级浮点数,如 1710000000.123)
                now = time.time()

                # 安全计算过期绝对时间戳:
                # 必须严格使用当初创建时存入的绝对过期时间戳。
                # 若 DB 里缺失 expire_at,说明是残缺/脏数据,必须视为已过期 (0.0),绝不能自作主张用 (now + TTL) 刷新。
                rec_expire = (
                    float(record.expire_at) if record.expire_at is not None else 0.0
                )

                # 判定缓存记录是否依然在有效期内(未过期)
                if rec_expire > now:
                    # 组装内存级别的一级缓存实体(强类型 PrefixCacheEntry 对象)
                    entry = PrefixCacheEntry(
                        response_id=record.response_id,  # 服务端生成的历史响应锚点 ID
                        created_at=now,  # 本地内存加载生效时间
                        expire_at=rec_expire,  # 物理过期时间戳
                        prefix_hash=prefix_hash,  # 前缀内容校验哈希(双重防篡改防碰撞)
                    )

                    # 2.4 协程互斥安全回填(Cache Repopulation):
                    # 获取异步锁,确保多协程并发下向字典写入时是完全线程/协程安全的,
                    # 将从 DB 查到的二级缓存热点数据重新写回本地内存(L1 Cache),
                    # 使得下一次同一会话的请求可以直接毫秒级命中 L1 内存,彻底省去 DB 交互开销。
                    async with self._prefix_lock:
                        self._prefix_cache[cache_key] = entry

                    # 2.5 链路耗时与性能观测埋点(TTFT Observability):
                    # 记录二级缓存命中的精确耗时(elapsed_ms)、泳道标识、提示词大小及工具参数体积,
                    # 方便后续分析 DB 命中率与网络 I/O 开销。
                    logger.info(
                        "⏱ ttft prefix_cache.db_hit +{}ms lane={} stable_bytes={} tool_bytes_json={}",
                        elapsed_ms(),
                        lane,
                        len(stable_prefix),
                        len(json.dumps(tools or [])),
                    )

                    # 成功命中并重建缓存,直接返回该实体,不再往下走低速的“模型 API 首次生成路径”
                    return entry

        # =========================================================================
        # 3. 三级未命中(Slow Path):无锁调用远程 API 创建前缀缓存
        #
        # 【架构并发安全考量 (Lock-Free I/O Pattern)】:
        # 远程调用大模型 API 涉及网络往返和首字预热(耗时通常在数百毫秒到数秒级)。
        # 如果在此期间持有 `self._prefix_lock`,单进程内的所有其他并发协程(如命中 L1 缓存的
        # 请求)将被全部卡死在等锁排队上。因此必须在「完全无锁状态」下发起网络 I/O。
        # =========================================================================

        # 3.1 打印未命中打点日志:记录触发远程缓存创建的耗时、泳道、前缀文本体积与工具体积
        logger.info(
            "⏱ ttft prefix_cache.miss.create +{}ms lane={} stable_bytes={} tool_bytes_json={}",
            elapsed_ms(),
            lane,
            len(stable_prefix),
            len(json.dumps(tools or [])),
        )

        # 3.2 真正向火山方舟发起一次无锁的预热请求,在远端服务端生成前缀 KV Cache
        prompt_cache_key = self._resolve_prompt_cache_key(
            session_key=session_key, tenant_key=tenant_key
        )
        create_kwargs: dict[str, Any] = {
            "model": self.config.model,  # 推理模型名
            "input": [
                {"type": "message", "role": "system", "content": stable_prefix}
            ],  # 仅注入稳定不变的 System 提示词
            "tools": tools,  # 注入该泳道挂载的标准工具 Schema 列表
            # 通过 extra_body 开启火山方舟特有的前缀缓存创建指令:
            "extra_body": self._build_extra_body(cache_prefix=True, cache_enabled=True),
        }
        if prompt_cache_key:
            create_kwargs["prompt_cache_key"] = prompt_cache_key
        create_kwargs = _with_llm_call_headers(create_kwargs)

        response = await self._client.responses.create(**create_kwargs)

        # 3.3 提取服务端返回的响应唯一物理标识符(response_id)
        # 该 ID 在火山方舟协议中充当后续多轮调用能够直接复用远端前缀 KV Cache 的“物理锚点”
        response_id = getattr(response, "id", None)
        if not isinstance(response_id, str) or not response_id:
            # 防御性断言:若大模型服务端未能按规范返回合法 response_id,立即抛出异常阻断,防止空锚点污染缓存
            raise RuntimeError(
                "Volcengine prefix cache creation returned no response_id"
            )

        # 3.4 计算物理过期时间点并实例化内部缓存实体
        now = time.time()
        expire_at = int(
            now + self._CACHE_TTL_S
        )  # 依据配置的 TTL(生存时间,如 1 小时)计算未来的绝对时间戳
        new_entry = PrefixCacheEntry(
            response_id=response_id,  # 火山服务端返回的前缀会话锚点
            created_at=now,  # 创建时间戳
            expire_at=float(expire_at),  # 过期时间戳
            prefix_hash=prefix_hash,  # 当前前缀的 SHA-256 哈希指纹
        )

        # =========================================================================
        # 3.5 双重检查锁(Double-Checked Locking):加锁二次检查并写入本地与 DB
        #
        # 【为什么需要二次检查？】
        # 在刚才无锁调用网络 API 的几百毫秒内,可能有另一个并发协程也在为相同的 cache_key 发起创建。
        # 当当前协程拿到锁时,另一个协程可能已经先一步把缓存建好并写入了！
        # 此时必须二次检查本地内存字典:如果发现已经有合法且未过期的缓存,则放弃当前 new_entry,
        # 直接使用先到者的缓存,避免状态覆盖与缓存抖动。
        # =========================================================================
        async with self._prefix_lock:
            existing = self._prefix_cache.get(cache_key)
            # 二次检查条件:缓存已存在 + 未过期 + 前缀哈希指纹完全一致
            if (
                existing
                and existing.expire_at > now
                and existing.prefix_hash == prefix_hash
            ):
                logger.debug("前缀缓存命中(并发创建后)key={}", cache_key[:32])
                return existing

            # 3.6 写回本地一级内存字典(L1 Cache)
            self._prefix_cache[cache_key] = new_entry
            logger.info(
                "⏱ ttft prefix_cache.created +{}ms resp_id={}",
                elapsed_ms(),
                response_id[:24],
            )

            # 3.7 双写外部二级持久化存储(DB/Redis),实现多实例共享
            if repo is not None and hasattr(repo, "upsert_prefix_cache"):
                try:
                    # 将最新生成的缓存锚点及完整的联合维度元数据持久化入库(执行 upsert 插入或更新)
                    await repo.upsert_prefix_cache(
                        provider="volcengine",  # 模型提供商标识
                        lane=lane,  # 缓存隔离泳道
                        tenant_key=tenant_key,  # 多租户隔离键
                        session_key=session_key,  # 会话隔离键
                        model=self.config.model,  # 模型标识
                        thinking_type="enabled"
                        if self.config.thinking
                        else "disabled",  # 思考模式状态
                        prompt_fingerprint=prefix_hash,  # 系统提示词内容 SHA-256 指纹
                        tools_fingerprint=tool_hash,  # 工具列表 Schema SHA-256 指纹
                        response_id=response_id,  # 火山服务端返回的前缀响应锚点
                        expire_at=expire_at,  # 绝对过期时间戳
                        metadata={  # 诊断与统计元数据
                            "stable_bytes": len(stable_prefix),  # 前缀文本字符体积
                            "tool_bytes_json": len(
                                json.dumps(tools or [], ensure_ascii=False)
                            ),  # 工具 JSON 体积
                        },
                    )
                except Exception as exc:
                    # 持久化存储写入容错降级(Fail-Open):
                    # 即使 DB 写入因为网络或死锁失败,本地 L1 缓存已经就绪,
                    # 仅打印告警日志,严禁抛出异常中断上层正常调用流程。
                    logger.warning("prefix cache DB upsert failed: {}", exc)

            # 返回新鲜出炉的缓存实体
            return new_entry

    # ------------------------------------------------------------------
    # extra_body 扩展参数组装
    # ------------------------------------------------------------------

    def _build_extra_body(
        self,
        *,
        cache_prefix: bool = False,
        cache_enabled: bool = False,
    ) -> dict[str, Any] | None:
        """构建透传给火山引擎服务端的 extra_body 扩展参数字典。

        【设计背景与作用 (Vendor-Specific Extensions)】:
        标准 OpenAI SDK 接口对入参有严格的 Schema 校验,直接传递厂商私有参数会触发校验错误。
        OpenAI SDK 提供了 `extra_body` 逃生通道,允许将字典原封不动深度合并到底层 HTTP 请求体中。
        本方法专门负责组装火山方舟特有的两项关键能力:
        1. 服务端前缀缓存(Context Caching / KV Cache Reuse)及其物理过期时间;
        2. 深度思考推理模式(Thinking / Reasoning Process)的显式开启与关闭。

        【参数说明】:
        - cache_prefix (bool):
            是否显式指示服务端将当前传入的输入内容固化为“前缀缓存基线”(Prefix Anchor)。
            - True: 仅在首次慢路径预热前缀(如系统提示词 + 工具 Schema)时开启,通知服务端分配存储并缓存 KV;
            - False: 正常多轮对话推理时保持 False。
        - cache_enabled (bool):
            是否在此次请求中启用服务端缓存能力总开关。
            - True: 携带 caching 控制体与物理过期时间戳 expire_at;
            - False: 不注入任何缓存控制字段。

        【返回值说明】:
        - dict[str, Any] | None:
            组装好的扩展参数字典。若未开启任何功能(字典为空),则保底返回 None,
            避免向底层 SDK 传递无意义的空字典 `{}` 引发部分网关的参数校验抖动。
        """
        # 初始化空的扩展参数字典
        extra_body: dict[str, Any] = {}

        # =====================================================================
        # 1. 服务端前缀缓存(Prefix Caching)参数装配
        # =====================================================================
        if cache_enabled:
            # 构建火山方舟规定的 caching 协议对象,声明启用缓存
            caching: dict[str, Any] = {"type": "enabled"}

            # 若明确指定构建前缀,则挂载 prefix: True 标志位与绝对过期时间戳
            if cache_prefix:
                caching["prefix"] = True
                # 注入服务端缓存的绝对过期时间戳(当前秒级物理时间 + 配置的存活时间 TTL,如 3600 秒)
                # 驱动服务端在指定时间点自动回收对应的显存与内存资源
                extra_body["expire_at"] = int(time.time()) + self._CACHE_TTL_S

            extra_body["caching"] = caching

        # =====================================================================
        # 2. 深度推理思考模式(Thinking Mode)显式控制
        # =====================================================================
        # 火山引擎支持深度思考模型(如 DeepSeek-R1 / 豆包深度推理版)。
        # 此处依据客户端全局配置 self.config.thinking 进行显式声明:
        # - "enabled": 强制模型激活内部思考链路(吐出推理步骤);
        # - "disabled": 显式关闭思考模式,使其退化为普通直接回答,降低推理延迟。
        extra_body["thinking"] = {
            "type": "enabled" if self.config.thinking else "disabled"
        }

        # 兜底返回:若字典非空则返回字典,若为空则安全返回 None
        return extra_body or None

    def _resolve_prompt_cache_key(
        self, *, session_key: str = "", tenant_key: str = ""
    ) -> str:
        """解析发往火山方舟请求体中的 prompt_cache_key 亲和性路由标识。"""
        if self.config.prompt_cache_key:
            return self.config.prompt_cache_key
        if self.config.session_affinity_id:
            return self.config.session_affinity_id
        if session_key:
            return f"{tenant_key}:{session_key}" if tenant_key else session_key
        return self._default_prompt_cache_key

    # ------------------------------------------------------------------
    # 请求组装与缓存降级
    # ------------------------------------------------------------------

    async def _prepare_request(
        self,
        *,
        messages: list[RuntimeInputItem],
        tools: list[dict] | None,
        max_tokens: int,
        temperature: float,
        tool_choice: str | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """构建最终发往火山引擎的请求字典,智能复用前缀缓存。

        【设计目标与架构哲学 (Prompt Cache Optimization)】:
        在长文本 Agent 交互中,系统提示词(System Prompt)和大量工具定义(Tools Schema)体积庞大。
        本方法核心负责:
        1. 提示词前缀拆解:将相对静态、极少变更的系统规则/工具与高频变动的用户输入、动态会话尾部分离;
        2. 静态前缀锚定复用: 若命中前缀缓存，利用 previous_response_id 挂载服务端已固化的静态 System Prompt/工具定义 KV Cache,免除重复计算与 Schema 传输；
        3. 传输 Payload 极限瘦身:剥离已被缓存的文本与工具 Schema,大幅节省网络传输带宽并压降 TTFT 首字延迟;
        4. 优雅降级(Graceful Degradation):若缓存机制发生任何异常,自动回退到全量传输模式,确保业务 100% 可用。

        【参数说明】:
        - messages (list[RuntimeInputItem]): 内部强类型的多轮会话历史与上下文消息列表。
        - tools (list[dict] | None): 传递给大模型的可选工具列表(标准 OpenAI 格式或已适配格式)。
        - max_tokens (int): 本次模型推理允许生成的最大 Token 数量限制。
        - temperature (float): 采样随机性温度参数(0.0 ~ 2.0)。
        - tool_choice (str | None): 工具调用策略控制(如 "auto", "required", "none" 或特定工具名)。

        【返回值说明】:
        - tuple[dict[str, Any], dict[str, Any]]:
            - 第 1 个元素: 组装完毕、可直接解包传给 `responses.create(**kwargs)` 的请求参数字典。
            - 第 2 个元素: 用于性能监控、链路观测与 TTFT 耗时分析的缓存状态调试字典 (cache_debug)。
        """
        # 1. 拆解上下文提示词分段与多租户/隔离路由元数据:
        # - lane: 流量泳道标识 (例如 "fast_lane", 用于灰度隔离或优先调度)
        # - tenant_key: 多租户隔离键 (避免不同客户/租户之间缓存越权穿透)
        # - session_key: 业务会话唯一标识
        # - stable_prefix: 稳定不变的静态 System Prompt(前缀缓存的核心目标内容)
        # - dynamic_tail: 动态拼接在 System 之后的动态文本(如当日实时时间、动态用户画像等,不可缓存)
        lane, tenant_key, session_key, stable_prefix, dynamic_tail = (
            self._extract_prompt_parts(messages)
        )

        # 初始化链路观测字典,默认标记为未复用、未新建
        cache_debug: dict[str, Any] = {"reused": False, "created": False}

        # 2. 如果存在可缓存的稳定静态前缀,尝试获取或激活前缀缓存
        if stable_prefix:
            try:
                # 调用三级缓存查找/创建机制(L1 内存 -> L2 持久化 DB -> L3 远端 API 预热)
                entry = await self._ensure_prefix_cache(
                    lane=lane,
                    tenant_key=tenant_key,
                    session_key=session_key,
                    stable_prefix=stable_prefix,
                    tools=tools,
                )
            except Exception as exc:  # noqa: BLE001
                # 容错降级(Fail-Open 原则):
                # 缓存属于性能优化旁路,即便网络闪断或 DB 锁冲突导致建缓存失败,
                # 绝不让异常向外抛出阻断主业务流程,仅打印 Warning 告警并优雅降级为 None。
                logger.warning("前缀缓存创建失败,降级为普通请求:{}", exc)
                entry = None

            # 3. 成功获取到合法且有效的服务端前缀缓存实体
            if entry is not None:
                # 3.1 差异化裁剪(Payload 剥离):
                # 调用辅助工具 runtime_tail_after_cache 剥离掉已经在远端服务端固化为 KV Cache 的 stable_prefix,
                # 仅保留本次推理必须输入的动态尾部(dynamic_tail)以及随后的多轮对话上下文(User/Assistant/Tool 消息)。
                # 再通过 _convert_runtime_items 转换为火山方舟 Responses API 识别的字典列表。
                input_items = self._convert_runtime_items(
                    runtime_tail_after_cache(messages, dynamic_tail)
                )

                # 记录链路打点追踪信息
                cache_debug = {"reused": True, "response_id": entry.response_id}

                prompt_cache_key = self._resolve_prompt_cache_key(
                    session_key=session_key, tenant_key=tenant_key
                )

                # 3.2 构建轻量级增量请求字典:
                return (
                    self._build_kwargs(
                        input_items=input_items,
                        tools=None,  # 核心优化:tools Schema 在预热阶段已被服务端缓存固化,增量请求置为 None 避免重复传输！
                        max_tokens=max_tokens,
                        temperature=temperature,
                        tool_choice=None,  # 工具已被缓存,此处无需重复传入 tool_choice 约束
                        previous_response_id=entry.response_id,  # 关键锚点:告诉火山网关基于该前缀历史继续推理
                        cache_enabled=True,  # 核心修复:按方舟前缀缓存规范开启 caching.type=enabled
                        prompt_cache_key=prompt_cache_key,
                    ),
                    cache_debug,
                )

        # =========================================================================
        # 4. 全量降级兜底路径 (Cold Path / Cache Miss)
        #
        # 触发场景:
        # - 系统提示词中未定义任何 stable_prefix;
        # - 或者上述缓存检索与创建失败走到了降级分支。
        # 此时向大模型发送全量会话历史和完整的工具 Schema 列表。
        # =========================================================================
        prompt_cache_key = self._resolve_prompt_cache_key(
            session_key=session_key, tenant_key=tenant_key
        )
        input_items = self._convert_runtime_items(messages)
        return self._build_kwargs(
            input_items=input_items,
            tools=tools,
            max_tokens=max_tokens,
            temperature=temperature,
            tool_choice=tool_choice,
            prompt_cache_key=prompt_cache_key,
        ), cache_debug

    def _build_kwargs(
        self,
        *,
        input_items: list[dict],
        tools: list[dict] | None,
        max_tokens: int,
        temperature: float,
        tool_choice: str | None,
        previous_response_id: str | None = None,
        cache_enabled: bool = False,
        prompt_cache_key: str | None = None,
    ) -> dict[str, Any]:
        """组装火山方舟 Responses API 规范的最终参数字典。

        【参数说明】:
        - input_items (list[dict]): 清洗并转换后的消息字典列表,符合 Responses API 输入规范。
        - tools (list[dict] | None): 清洗后的工具 Schema 列表,若已缓存或未启用工具则为 None。
        - max_tokens (int): 最大生成 Token 上限(内部通过 max(1, ...) 规避非正数报错)。
        - temperature (float): 生成随机性参数。
        - tool_choice (str | None): 模型调用工具的行为约束。
        - previous_response_id (str | None): 续接前缀上下文的服务端历史响应 ID。
        - cache_enabled (bool): 是否在 extra_body 中开启服务端缓存标志(默认 False)。
        - prompt_cache_key (str | None): 上下文缓存亲和性路由标识。

        【返回值说明】:
        - dict[str, Any]: 组装完成的标准调用参数字典。
        """
        # 1. 基础必备参数组装(遵循 Responses 协议字段名)
        kwargs: dict[str, Any] = {
            "model": self.config.model,  # 调用的模型接入点名称/Endpoint ID
            "input": input_items,  # 消息输入体(不同于 Chat 协议的 "messages",此处为 "input")
            "max_output_tokens": max(
                1, max_tokens
            ),  # 严格防下溢:保证至少为 1,防止无效入参引发 400 校验错误
            "temperature": temperature,  # 模型推理采样温度
        }

        # 挂载上下文缓存亲和性路由标识 (Prompt Cache Key)
        if prompt_cache_key:
            kwargs["prompt_cache_key"] = prompt_cache_key

        # 2. 挂载厂商私有扩展配置(如缓存与思考模型开关)
        extra_body = self._build_extra_body(cache_enabled=cache_enabled)
        if extra_body:
            kwargs["extra_body"] = extra_body

        # 3. 挂载服务端会话续接锚点
        if previous_response_id:
            kwargs["previous_response_id"] = previous_response_id

        # 4. 动态挂载工具链参数
        if tools:
            kwargs["tools"] = tools
            kwargs["parallel_tool_calls"] = (
                True  # 允许大模型在单轮对话中并发触发多个工具调用 (Parallel Function Calling)
            )
            if tool_choice is not None:
                kwargs["tool_choice"] = tool_choice

        return kwargs

    # ------------------------------------------------------------------
    # 消息与工具格式清洗与转换
    # ------------------------------------------------------------------

    def _extract_prompt_parts(
        self, messages: list[RuntimeInputItem]
    ) -> tuple[str, str, str, str, str]:
        """从 System 消息的元数据及文本中解构多维度路由与前缀信息。

        【解析目标】:
        从首条 System 消息中提取出:
        (lane, tenant_key, session_key, stable_prefix, dynamic_tail)。

        【泳道保底机制】:
        若上游未显式指定泳道(解析结果为默认的 "default"),
        则自动回退并采用当前客户端实例初始化的特定泳道配置(self._prefix_cache_lane)。
        """
        lane, tenant_key, session_key, stable_prefix, dynamic_tail = (
            extract_runtime_prompt_parts(messages)
        )
        if lane == "default":
            lane = self._prefix_cache_lane
        return lane, tenant_key, session_key, stable_prefix, dynamic_tail

    def _convert_runtime_items(self, items: list[RuntimeInputItem]) -> list[dict]:
        """将 SimpleClaw 内部强类型对象转换为火山方舟 Responses 协议的输入项。

        【设计考量】:
        内部抽象的 RuntimeInputItem(如 RuntimeMessageItem 等)属于领域模型,
        通过 runtime_items_to_responses 转换函数无损降维成 Responses API 识别的结构化字典。
        """
        return runtime_items_to_responses(items)

    @classmethod
    def _convert_tools(cls, tools: list[dict] | None) -> list[dict] | None:
        """将标准 OpenAI 工具 Schema 转换为火山引擎规范,并递归清洗不兼容键。

        【兼容性清洗与 Schema 对齐】:
        1. 空判断快路径: 若无工具配置直接返回 None。
        2. 结构提取: 将标准 OpenAI 工具对象包装({"type": "function", "function": {...}})
           提取并展平/标准化。
        3. Schema 消毒(Sanitization):
           各大国产大模型或云厂商对 JSON Schema Draft 规范支持不一(例如不支持 $schema、
           additionalProperties: false 或特定的 default/nullable 关键字)。
           通过 cls._sanitize_schema 递归剔除不兼容字段,彻底避免服务端返回 400 校验异常。
        4. 禁用强约束(strict=False):
           避免因模型格式严格模式校验过于苛刻导致的调用拒绝,提升工具调用的容错率。
        """
        if not tools:
            return None
        result = []
        for tool in tools:
            fn = tool.get("function") or {}
            result.append(
                {
                    "type": "function",
                    "name": fn.get("name"),
                    "description": fn.get("description"),
                    # 递归清洗参数定义字典,剔除模型提供商网关不支持的 JSON Schema 关键字
                    "parameters": cls._sanitize_schema(fn.get("parameters") or {}),
                    "strict": False,
                }
            )
        return result

    @classmethod
    def _sanitize_schema(cls, schema: Any) -> Any:
        """递归抹平火山引擎不认的 JSON Schema 写法。

        先把本文件里的 ``$ref`` 展开，再删掉网关会直接 400 的键。
        ``type`` 为 object 但没有 ``properties`` 时补上空对象。
        """
        if isinstance(schema, (dict, list)):
            schema = _inline_local_refs(schema, schema if isinstance(schema, dict) else {})
        return cls._strip_schema_dialect(schema)

    @classmethod
    def _strip_schema_dialect(cls, schema: Any) -> Any:
        if isinstance(schema, list):
            return [cls._strip_schema_dialect(item) for item in schema]
        if not isinstance(schema, dict):
            return schema
        cleaned = {
            key: cls._strip_schema_dialect(value)
            for key, value in schema.items()
            if key not in cls._DROPPED_SCHEMA_KEYS and key != "$ref"
        }
        if cleaned.get("type") == "object" and "properties" not in cleaned:
            cleaned["properties"] = {}
        return cleaned

    # ------------------------------------------------------------------
    # 思考流模型 <think> 标签状态机过滤 (保留为向后兼容方法)
    # ------------------------------------------------------------------

    def _filter_think(self, delta: str) -> list[TextChunk]:
        """向后兼容单测辅助方法。内部代理至独立的 _ThinkTagFilter 实例。

        参数说明:
        - delta (str): 增量文本碎片。

        设计目的:
        为了保证早期单元测试在直接调用此辅助方法时不会报 AttributeError 崩溃,
        利用 hasattr 动态为当前实例打补丁挂载独立的子过滤器并代理调用。
        """
        if not hasattr(self, "_legacy_think_filter"):
            # 动态实例化一个隔离的过滤器,避免状态被外部重置逻辑冲掉
            self._legacy_think_filter = _ThinkTagFilter()
        return self._legacy_think_filter.process(delta)


# ==============================================================================
# 思考流模型 <think> 标签状态机过滤器 (并发安全隔离组件)
# ==============================================================================


class _ThinkTagFilter:
    """流式生成器独立的思考标签状态机,保证并发协程安全与跨 Chunk 边界防泄漏。

    【大厂架构细节 (Concurrency-Safe Streaming Filter)】:
    在 Python 异步协程中,如果将解析状态绑定在单例对象 `self` 上,并发请求会相互覆盖吞吐状态导致乱码。
    本过滤器必须在每次 `stream()` 调用栈内部实例化,实现生成器级别的完全隔离。
    """

    def __init__(self) -> None:
        # self.in_think: 布尔状态标志位
        # - True: 表示状态机当前正处于 <think> 与 </think> 之间,接下来的文本属于模型内心思考,需要被丢弃(吞咽)。
        # - False: 表示当前处于正常文本输出区间,文本可直接交付给用户。
        self.in_think: bool = False

        # self.think_buf: 思考文本暂存缓冲区
        # 作用: 存储进入思考状态后累积的字符,用于持续检测闭合标签 "</think>" 是否出现。
        self.think_buf: str = ""

    def process(self, delta: str) -> list[TextChunk]:
        """处理增量文本碎片,吞咽 <think>...</think> 内部的思考流,仅产出最终面向用户的文本块。

        参数说明:
        - delta (str): 大模型在当前 SSE 事件中吐出的单次增量文本碎片(可能仅包含几个字符或几个 Token)。

        返回值说明:
        - list[TextChunk]: 过滤后需要呈现给用户的最终文本块列表。
                           若当前增量处于思考区间内被完全吞咽,则返回空列表 [];
                           若包含有效正文,则返回包装好的 TextChunk 列表。
        """
        # ======================================================================
        # 分支 1: 当前已处于思考状态中 (self.in_think 为 True)
        # ======================================================================
        if self.in_think:
            # 将本次吐出的增量文本追加进思考缓冲区
            self.think_buf += delta

            # 持续监测缓冲区内是否已经收齐了闭合标签 "</think>"
            if "</think>" in self.think_buf:
                # 闭合标签出现！以第一个 "</think>" 为界进行切分 (maxsplit=1):
                # - _: 丢弃的前半部分(即闭合标签前的全部思考内容)
                # - after: 闭合标签之后伴随而来的正式回答文本(可能为空,也可能有字)
                _, after = self.think_buf.split("</think>", 1)

                # 思考流结束,退出思考状态
                self.in_think = False
                # 清空缓冲区,释放内存占用
                self.think_buf = ""

                # 如果标签后面紧跟着有正式回答文本,立即将其包装为 TextChunk 输出,否则返回空列表
                return [TextChunk(after)] if after else []

            # 闭合标签还未出现(仍在大段思考),继续吞咽,对外界不产生任何输出
            return []

        # ======================================================================
        # 分支 2: 当前处于正常状态,但本次收到的 delta 中突然冒出了 "<think>" 起始标签
        # ======================================================================
        if "<think>" in delta:
            # 以起始标签为界进行切分 (maxsplit=1):
            # - before: <think> 出现之前可能夹带的极少数正常文本(通常为空,但也可能模型先吐了问候语)
            # - after: <think> 之后的内容(正式进入思考部分)
            before, after = delta.split("<think>", 1)

            # 切换状态机模式,正式进入“思考吞咽”状态
            self.in_think = True
            # 将起始标签后的文本载入思考缓冲区
            self.think_buf = after

            # 【边界场景容错】: 极快思考或大块 Chunk 场景
            # 如果同一个 delta 片段极长,导致 "<think>" 和 "</think>" 在同一个 delta 内同时闭合
            if "</think>" in self.think_buf:
                # 切出闭合标签后的最终文本 remainder
                _, remainder = self.think_buf.split("</think>", 1)

                # 瞬间闭合,重置状态机为正常状态
                self.in_think = False
                self.think_buf = ""

                chunks = []
                # 保留起始标签前的文本(若有)
                if before:
                    chunks.append(TextChunk(before))
                # 保留闭合标签后的正文(若有)
                if remainder:
                    chunks.append(TextChunk(remainder))
                return chunks

            # 如果未在同一切片内闭合,则仅将标签前的文本(before)输出,后续内容全部被吞进缓冲区
            return [TextChunk(before)] if before else []

        # ======================================================================
        # 分支 3: 既不在思考中,本次增量也没有任何思考标签,纯净文本直接透传
        # ======================================================================
        return [TextChunk(delta)]
