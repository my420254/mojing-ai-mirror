"""
【SimpleClaw 模型提供方配置数据类 (LLM Provider Configs)】

================================================================================
【配置设计与安全规范】
1. 「严禁明文硬编码」:
   切勿将 API Key 或访问网关地址直接写在代码中。生产与开发环境必须严格通过系统环境变量
   或 `.env` 文件动态注入。
2. 「会话亲和性 (Session Affinity)」:
   现代大模型云服务商(如火山引擎豆包)的前缀缓存往往分布在不同的 GPU 推理集群节点上。
   通过向 HTTP 请求头注入固定的 `session_affinity_id`,可以确保同一用户的连续多轮对话
   始终路由到同一台物理宿主机或缓存代理节点,将前缀缓存命中率由 20% 暴力提升至 95% 以上!
3. 「高扩展性」:
   新增其他模型厂商(如 OpenAI、Claude、DeepSeek)时,只需在此定义对应的 `XxxConfig` 即可。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class VolcengineConfig:
    """火山引擎 / 豆包 (Doubao) API 的网络连接与模型推理生成配置。

    【参数详解】:
        api_key (str):
            【作用】火山引擎 API 访问密钥。
        api_base (str | None):
            【作用】自定义网关 Base URL(若为内网专线或企业私有网关时配置,默认走官方公网地址)。

        model (str):
            【作用】目标接入点 ID 或模型名称,默认使用 `"doubao-seed-2-0-pro-260215"`。

        temperature (float):
            【作用】采样温度(默认 0.7)。值越低输出越稳定严谨,值越高创意性越强。
        max_tokens (int):
            【作用】单次请求最大允许生成的 Token 数量上限(默认 4096)。
        thinking (bool):
            【作用】是否开启深度思考流(针对 DeepSeek-R1 或类似推理增强模型)。
        prefix_cache (bool):
            【作用】是否开启火山引擎 Responses API 显式前缀缓存功能(默认 True)。

        session_affinity_id (str | None):
            【兼容配置】稳定的进程级或会话级亲和性令牌(Affinity Token)。

        prompt_cache_key (str | None):
            【火山方舟官方规范】上下文缓存路由标识(Prompt Cache Key)。
            火山方舟网关会根据本参数将请求始终优先调度到持有热显存 KV Cache 的物理节点,
            避免跨节点调度导致的冷启动缓存重新加载。

        extra_headers (dict[str, str]):
            【作用】转发给底座 `AsyncOpenAI` 客户端的额外自定义 HTTP 请求头字典。
    """

    # --- 网络连接 ---
    api_key: str
    api_base: str | None = None

    # --- 模型名称 ---
    model: str = "doubao-seed-2-0-pro-260215"

    # --- 推理生成超参 ---
    temperature: float = 0.7
    max_tokens: int = 4096
    thinking: bool = False          # 启用扩展思考（R1 风格模型）
    prefix_cache: bool = True       # 启用 Responses API 显式前缀缓存

    # --- 缓存调度 ---
    session_affinity_id: str | None = None
    prompt_cache_key: str | None = None

    # --- HTTP 扩展头 ---
    extra_headers: dict[str, str] = field(default_factory=dict)
