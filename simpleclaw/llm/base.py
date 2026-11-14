"""
【LLMProvider 抽象提供方基类与缓存契约 (LLM Provider Interface & Cache Contract)】

================================================================================
【核心职责与契约规范】
`LLMProvider` 是 SimpleClaw 智能体主循环 (`ReactLoop`) 与底层各大模型厂商之间的官方契约。
它规定了主流程只关注流式交互,所有与网络协议、瞬时故障重试、前缀缓存绑定的脏活累活全部在驱动层消化。

================================================================================
【前缀缓存约定 (Prefix Cache Protocol)】
为了解决超长 System Prompt 导致的高延迟与巨额 Token 账单问题,框架在协议层支持了「前缀缓存元数据」:
调用方(ContextBuilder)在构建 System Prompt 时将其明确解构:
```python
RuntimeMessageItem(
    role="system",
    content="<完整的回退内容>",
    metadata={
        "cache_tenant_key": "<租户 ID,用于多租户缓存硬隔离>",
        "cache_stable_prefix": "<静态稳定部分:全局行为法则 + 工具全部 JSON Schema>",
        "cache_dynamic_tail": "<动态变化部分:用户专属画像 + 长期记忆 + 会话当前状态>",
    },
)
```
- 支持前缀缓存的提供方(如 `VolcengineLLM`):
  会预先将 `cache_stable_prefix` 写入服务端缓存获得 `response_id`,
  在正式对话时仅发送动态尾部与上下文,通过 `previous_response_id` 命中缓存!
- 不支持缓存的普通提供方:
  直接使用 `content` 兜底发送,完全无视 `metadata`,做到向下完美兼容!
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from typing import AsyncIterator

from loguru import logger
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception,
    stop_after_attempt,
    wait_none,
    wait_random_exponential,
)

from simpleclaw.llm.chunks import Chunk, TextChunk
from simpleclaw.llm.config import VolcengineConfig
from simpleclaw.runtime.items import RuntimeInputItem

# 已支持的配置类型联合体(未来支持新厂商时在此横向扩展)
ProviderConfig = VolcengineConfig
# 模型输入类型别名: 强类型运行时项列表
LLMInput = list[RuntimeInputItem]


class LLMProvider(ABC):
    """ReactLoop 与任意底层 LLM 后端通信的抽象基类。

    【核心保证】:
    任何继承本类的子类,唯一必须实现的方法是 `stream()`。
    该方法必须 yield 规范化的 `TextChunk` 或 `ToolCallChunk` 对象。
    上层主循环绝不会看到任何特定厂商的私有 API 事件。
    """

    # 默认指数退避重试阶梯(秒): 第一次等 1s,第二次等 2s,第三次等 4s
    _RETRY_DELAYS: tuple[int, ...] = (1, 2, 4)

    # 判定为「网络/服务端瞬时可恢复错误」的关键词特征库
    _TRANSIENT_MARKERS: tuple[str, ...] = (
        "429",            # 限流 (Rate Limit)
        "rate limit",     # 触发流控
        "500",            # 服务端内部错误
        "502",            # 错误网关 (Bad Gateway)
        "503",            # 服务暂时不可用 (Service Unavailable)
        "504",            # 网关超时 (Gateway Timeout)
        "overloaded",     # 模型算力过载
        "timeout",        # 请求超时
        "timed out",      # 读写超时
        "connection",     # TCP 连接断开 / 抖动
        "server error",   # 通用服务端报错
    )

    def __init__(
        self,
        config: ProviderConfig,
        *,
        fallback_llm: LLMProvider | None = None,
    ) -> None:
        """保存厂商配置实例，以及可选的熔断降级备用模型。"""
        self.config = config
        self.fallback_llm = fallback_llm

    # ------------------------------------------------------------------
    # 核心抽象接口 — 子类必须实现
    # ------------------------------------------------------------------

    @abstractmethod
    async def stream(
        self,
        messages: LLMInput,
        tools: list[dict] | None = None,
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        tool_choice: str | None = None,
    ) -> AsyncIterator[Chunk]:
        """将 LLM 推理响应以规范化的 TextChunk / ToolCallChunk 流式迭代抛出。

        【子类实现的责任边界】:
        1. 必须在内部累积碎片参数,组装为完整的 `ToolCallChunk` 后再 yield 出来;
        2. 若模型输出包含 `<think>...</think>`(如 R1 思考流),必须按配置正确清洗或隔离;
        3. 负责识别并利用前缀缓存(Prefix Cache),实现 Token 与延迟的极致压降。

        【参数详解】:
            messages (LLMInput): 强类型上下文项列表。
            tools (list[dict] | None): 允许模型调用的工具 JSON Schema 列表。
            max_tokens (int | None): 最大生成 Token 上限(为 None 时回退到配置默认值)。
            temperature (float | None): 采样温度。
            tool_choice (str | None): 工具选择强制模式("auto" | "none" | "required")。
        """
        # 为类型检查器显式指明返回类型为异步生成器
        raise NotImplementedError
        yield TextChunk("")  # pragma: no cover

    # ------------------------------------------------------------------
    # 企业级高可用重试包装器 — 子类与上层均可免费享有
    # ------------------------------------------------------------------

    async def stream_with_retry(
        self,
        messages: LLMInput,
        tools: list[dict] | None = None,
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
        tool_choice: str | None = None,
    ) -> AsyncIterator[Chunk]:
        """带有智能指数退避与首字防重保底的 `stream()` 重试包装器。

        【大厂级流式重试哲学 (Safe Streaming Retry)】:
        流式请求在网络编程中极具挑战:
        - 如果在建立连接阶段就报了 429 或 503,此时客户端「尚未收到任何数据」,安全重试!
        - 但如果模型已经吐出了 10 个 token 给前端展示(`started = True`),此时若发生网络断开,
          绝对不能无脑重新请求一遍!否则会导致用户界面上出现重复的两段话!
        - 本方法通过 `started` 标记与瞬时错误嗅探,实现了 100% 幂等安全的防穿透重试!
        """
        delays = list(self._RETRY_DELAYS)
        max_attempts = len(delays) + 1
        max_wait = max(delays) if delays else 0
        wait_strategy = (
            wait_none()
            if max_wait <= 0
            else wait_random_exponential(multiplier=1, max=float(max_wait))
        )
        started = False

        def _should_retry(exc: BaseException) -> bool:
            if started or isinstance(exc, asyncio.CancelledError):
                return False
            return isinstance(exc, Exception) and self._is_transient_exception(exc)

        def _log_retry(retry_state: RetryCallState) -> None:
            exc = retry_state.outcome.exception() if retry_state.outcome else None
            sleep_for = retry_state.next_action.sleep if retry_state.next_action else 0.0
            logger.warning(
                "LLM 瞬时错误（第 {}/{} 次）,{}s 后重试:{}",
                retry_state.attempt_number,
                max_attempts,
                round(sleep_for, 3),
                str(exc)[:120],
            )

        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(max_attempts),
                wait=wait_strategy,
                retry=retry_if_exception(_should_retry),
                before_sleep=_log_retry,
                reraise=True,
            ):
                with attempt:
                    started = False
                    async for chunk in self.stream(
                        messages,
                        tools,
                        max_tokens=max_tokens,
                        temperature=temperature,
                        tool_choice=tool_choice,
                    ):
                        started = True  # 标记已产生首字输出,禁止回退重试
                        yield chunk
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if started or self.fallback_llm is None:
                raise
            fallback_model = getattr(
                getattr(self.fallback_llm, "config", None), "model", "fallback"
            )
            logger.warning(
                "主模型调用失败（未吐字），自动降级至备用模型 {}: {}",
                fallback_model,
                str(exc)[:160],
            )
            async for chunk in self.fallback_llm.stream_with_retry(
                messages,
                tools,
                max_tokens=max_tokens,
                temperature=temperature,
                tool_choice=tool_choice,
            ):
                yield chunk
            if hasattr(self, "last_usage") and hasattr(self.fallback_llm, "last_usage"):
                self.last_usage = dict(getattr(self.fallback_llm, "last_usage", {}) or {})

    # ------------------------------------------------------------------
    # 内部辅助方法
    # ------------------------------------------------------------------

    @classmethod
    def _is_transient_exception(cls, exc: Exception) -> bool:
        """优先依据结构化 HTTP 状态码与标准网络异常判定瞬时错误，未命中时再回退关键词匹配。"""
        status = getattr(exc, "status_code", None)
        if isinstance(status, int) and status in (429, 500, 502, 503, 504):
            return True
        if isinstance(exc, (TimeoutError, ConnectionError)):
            return True
        return cls._is_transient(str(exc))

    @classmethod
    def _is_transient(cls, message: str) -> bool:
        """嗅探报错信息中是否包含瞬时可自愈错误标志。"""
        lowered = message.lower()
        return any(marker in lowered for marker in cls._TRANSIENT_MARKERS)

    def _resolved(
        self,
        max_tokens: int | None,
        temperature: float | None,
    ) -> tuple[int, float]:
        """参数动态解析: 若调用方传入了则优先使用,否则回退到全局配置项。"""
        return (
            max_tokens if max_tokens is not None else self.config.max_tokens,
            temperature if temperature is not None else self.config.temperature,
        )
