"""企业级三层分布式令牌桶限流与高并发准入控制引擎（``Mojing.infra.rate_limiter``）。

整体防护体系参考 LiteLLM、Envoy AI Gateway 与 Portkey 的三层分级架构：
1. Tier 1：单租户分布式令牌桶（保证多租户公平隔离，防单用户刷量）
   - 基于 Redis Lua 脚本实现跨多 Worker Pod 的原子扣减；
   - Redis 断连时优雅降级为进程内本地令牌桶（TokenBucket）；
   - 触发限流返回 HTTP 429（``tenant_rate_limit_exceeded``）。
2. Tier 2：下游大模型 RPM 与 TPM 令牌桶（保护上游模型供应商配额）
   - 严格防击穿模型厂商硬配额阈值（如火山方舟 / OpenAI 180 RPM / 300,000 TPM）；
   - 同时追踪并发请求频次与预估/真实 Token 消耗量；
   - 超限返回 HTTP 429（``downstream_model_rpm_exhausted`` / ``downstream_model_tpm_exhausted``）。
3. Tier 3：全局在途并发准入与按优先级过载降载（Load Shedding）
   - 实时跟踪进程/集群在途并发槽位（默认上限 35）；
   - 高水位（>=80% 容量）降载规则：自动丢弃低优先级后台唤醒或预热任务
     （``load_shed_low_priority_activation``），全力保障前台交互用户聊天体验。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)

# 在 Redis 服务端原子执行的令牌桶补充与扣减 Lua 脚本
# 按墙钟经过时间懒惰计算新增令牌并完成原子扣减，消除 Read-Modify-Write 竞态
_LUA_TOKEN_BUCKET = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local now = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])

local data = redis.call('HMGET', key, 'tokens', 'last_updated')
local tokens = tonumber(data[1])
local last_updated = tonumber(data[2])

if not tokens or not last_updated then
    tokens = capacity
    last_updated = now
else
    local elapsed = math.max(0, now - last_updated)
    tokens = math.min(capacity, tokens + elapsed * refill_rate)
    last_updated = now
end

if tokens >= cost then
    tokens = tokens - cost
    redis.call('HMSET', key, 'tokens', tokens, 'last_updated', last_updated)
    redis.call('EXPIRE', key, ttl)
    return {1, tokens}
else
    redis.call('HMSET', key, 'tokens', tokens, 'last_updated', last_updated)
    redis.call('EXPIRE', key, ttl)
    return {0, tokens}
end
"""


class Priority(str, Enum):
    HIGH = "high"  # 实时硬件语音交互 / 前台活跃用户对话
    NORMAL = "normal"  # 标准小程序图文咨询请求
    LOW = "low"  # 后台系统唤醒 / 预缓存 / 批量异步同步任务


@dataclass
class TokenBucket:
    """用于单机模式及 Redis 故障切换兜底的进程内本地令牌桶。"""

    capacity: float
    refill_rate_per_sec: float
    tokens: float = field(init=False)
    last_update: float = field(init=False)

    def __post_init__(self) -> None:
        self.tokens = self.capacity
        self.last_update = time.monotonic()

    def consume(self, amount: float = 1.0) -> bool:
        now = time.monotonic()
        elapsed = now - self.last_update
        self.tokens = min(
            self.capacity, self.tokens + elapsed * self.refill_rate_per_sec
        )
        self.last_update = now

        if self.tokens >= amount:
            self.tokens -= amount
            return True
        return False


class MultiTierAgentRateLimiter:
    """支持分布式 Redis 原子控制与本地内存自动降级的企业级三层限流准入控制器。"""

    def __init__(
        self,
        *,
        redis_client: Any | None = None,
        tenant_rate_per_sec: float = 0.2,  # 单租户令牌恢复速率（约每分钟 12 次请求）
        tenant_burst: int = 6,  # 前台交互对话允许的短时突发请求桶容量
        model_name: str = "doubao-pro",
        model_rpm: int = 180,  # 上游商用大模型 API 每分钟请求数（RPM）配额上限
        model_tpm: int = 300_000,  # 上游商用大模型每分钟吞吐 Token 数（300,000 TPM）上限
        max_global_inflight: int = 35,  # 与 PostgreSQL 连接池（20）+ 有界排队容量匹配的全局在途并发上限
        shed_threshold_ratio: float = 0.80,  # 当在途并发达到 80% 水位时触发低优先级后台唤醒降载
        key_prefix: str = "mojing:ratelimit",
    ) -> None:
        self.redis = redis_client
        self.tenant_rate = tenant_rate_per_sec
        self.tenant_burst = float(tenant_burst)
        self.model_name = model_name
        self.model_rpm = model_rpm
        self.model_tpm = model_tpm
        self.key_prefix = key_prefix

        # 用于 Redis 不可用时的进程内本地兜底令牌桶映射
        self._tenant_buckets: dict[str, TokenBucket] = {}
        self.model_rpm_bucket = TokenBucket(
            capacity=model_rpm / 3.0, refill_rate_per_sec=model_rpm / 60.0
        )
        self.model_tpm_bucket = TokenBucket(
            capacity=model_tpm / 3.0, refill_rate_per_sec=model_tpm / 60.0
        )

        self.max_global_inflight = max_global_inflight
        self.shed_threshold = int(max_global_inflight * shed_threshold_ratio)
        self._inflight = 0
        self._lock = asyncio.Lock()

        # 限流拦截与放行统计遥测指标
        self.total_admitted: int = 0
        self.total_rejected: int = 0
        self.total_shedded: int = 0
        self.rejection_reasons: dict[str, int] = {}
        self.redis_fallback_count: int = 0

    @property
    def current_inflight(self) -> int:
        return self._inflight

    async def _redis_consume(
        self,
        key: str,
        capacity: float,
        refill_rate: float,
        cost: float,
        ttl_seconds: int = 3600,
    ) -> tuple[bool, float]:
        """通过 Redis Lua 脚本原子计算并扣减令牌桶额度。"""
        if self.redis is None:
            raise RuntimeError("Redis client not initialized")
        now_ts = time.time()
        result = await self.redis.eval(
            _LUA_TOKEN_BUCKET,
            1,
            key,
            float(capacity),
            float(refill_rate),
            float(cost),
            float(now_ts),
            int(ttl_seconds),
        )
        if isinstance(result, (list, tuple)) and len(result) >= 2:
            allowed = bool(result[0] == 1)
            remaining = float(result[1])
            return allowed, remaining
        return False, 0.0

    async def acquire_admission(
        self,
        tenant_key: str,
        priority: Priority = Priority.NORMAL,
        estimated_tokens: int = 1000,
    ) -> tuple[bool, str]:
        """对进入网关的请求依次执行非阻塞三层准入评估（全局并发/降载 -> 单租户桶 -> 模型 RPM/TPM）。"""
        # 第一阶段：快速占位内存并发计数器（耗时 < 0.005ms，杜绝在持锁期间发起网络 I/O）
        async with self._lock:
            # 第一层门槛：全局在途并发控制与基于优先级的过载降载
            if self._inflight >= self.max_global_inflight:
                self.total_rejected += 1
                self.rejection_reasons["global_concurrency_saturated"] = (
                    self.rejection_reasons.get("global_concurrency_saturated", 0) + 1
                )
                return False, "global_concurrency_saturated"

            if priority == Priority.LOW and self._inflight >= self.shed_threshold:
                self.total_rejected += 1
                self.total_shedded += 1
                self.rejection_reasons["load_shed_low_priority_activation"] = (
                    self.rejection_reasons.get("load_shed_low_priority_activation", 0)
                    + 1
                )
                return False, "load_shed_low_priority_activation"

            # 预占在途并发槽位
            self._inflight += 1

        # 第二阶段：无锁执行 Redis 令牌桶校验（支持多请求并行与超时保护）
        admitted = True
        reject_reason = ""

        try:
            # 第二层门槛：单租户分布式令牌桶（优先 Redis，异常时回退本地内存桶）
            admitted_tenant = False
            if self.redis is not None:
                try:
                    redis_key = f"{self.key_prefix}:tenant:{tenant_key}"
                    allowed, _ = await asyncio.wait_for(
                        self._redis_consume(
                            redis_key,
                            capacity=self.tenant_burst,
                            refill_rate=self.tenant_rate,
                            cost=1.0,
                            ttl_seconds=3600,
                        ),
                        timeout=0.8,
                    )
                    admitted_tenant = allowed
                except Exception as exc:
                    self.redis_fallback_count += 1
                    logger.warning(
                        "Redis rate limiter unavailable, falling back to in-memory: %s",
                        exc,
                    )
                    async with self._lock:
                        admitted_tenant = self._memory_consume_tenant(tenant_key)
            else:
                async with self._lock:
                    admitted_tenant = self._memory_consume_tenant(tenant_key)

            if not admitted_tenant:
                admitted = False
                reject_reason = "tenant_rate_limit_exceeded"
            else:
                # 第三层门槛：下游大模型全局 RPM 与 TPM 余量校验
                admitted_model = False
                if self.redis is not None:
                    try:
                        rpm_key = f"{self.key_prefix}:model_rpm:{self.model_name}"
                        tpm_key = f"{self.key_prefix}:model_tpm:{self.model_name}"

                        # 并行并发获取 RPM 与 TPM 令牌，节省 50% 网络延迟
                        res_rpm, res_tpm = await asyncio.wait_for(
                            asyncio.gather(
                                self._redis_consume(
                                    rpm_key,
                                    capacity=self.model_rpm / 3.0,
                                    refill_rate=self.model_rpm / 60.0,
                                    cost=1.0,
                                    ttl_seconds=300,
                                ),
                                self._redis_consume(
                                    tpm_key,
                                    capacity=self.model_tpm / 3.0,
                                    refill_rate=self.model_tpm / 60.0,
                                    cost=float(estimated_tokens),
                                    ttl_seconds=300,
                                ),
                            ),
                            timeout=0.8,
                        )
                        allowed_rpm, _ = res_rpm
                        allowed_tpm, _ = res_tpm

                        if not allowed_rpm:
                            admitted = False
                            reject_reason = "downstream_model_rpm_exhausted"
                        elif not allowed_tpm:
                            admitted = False
                            reject_reason = "downstream_model_tpm_exhausted"
                        else:
                            admitted_model = True
                    except Exception:
                        self.redis_fallback_count += 1
                        async with self._lock:
                            admitted_model = self._memory_consume_model(
                                estimated_tokens
                            )
                else:
                    async with self._lock:
                        admitted_model = self._memory_consume_model(estimated_tokens)

                if not admitted_model and not reject_reason:
                    admitted = False
                    reject_reason = "downstream_model_tpm_exhausted"

        except Exception as exc:
            logger.error("Rate limiter unexpected admission error: %s", exc)
            admitted = False
            reject_reason = "rate_limiter_internal_error"

        # 第三阶段：校验结果收敛与计数器回退
        if not admitted:
            async with self._lock:
                if self._inflight > 0:
                    self._inflight -= 1
                self.total_rejected += 1
                self.rejection_reasons[reject_reason] = (
                    self.rejection_reasons.get(reject_reason, 0) + 1
                )
            return False, reject_reason

        async with self._lock:
            self.total_admitted += 1
        return True, "admitted"

    def _memory_consume_tenant(self, tenant_key: str) -> bool:
        bucket = self._tenant_buckets.get(tenant_key)
        if bucket is None:
            bucket = TokenBucket(
                capacity=self.tenant_burst, refill_rate_per_sec=self.tenant_rate
            )
            self._tenant_buckets[tenant_key] = bucket
        return bucket.consume(1.0)

    def _memory_consume_model(self, estimated_tokens: int) -> bool:
        if not self.model_rpm_bucket.consume(1.0):
            self.total_rejected += 1
            self.rejection_reasons["downstream_model_rpm_exhausted"] = (
                self.rejection_reasons.get("downstream_model_rpm_exhausted", 0) + 1
            )
            return False
        if not self.model_tpm_bucket.consume(float(estimated_tokens)):
            self.total_rejected += 1
            self.rejection_reasons["downstream_model_tpm_exhausted"] = (
                self.rejection_reasons.get("downstream_model_tpm_exhausted", 0) + 1
            )
            return False
        return True

    async def release_admission(self) -> None:
        """单个对话回合执行结束时归还全局在途并发计数槽位。"""
        async with self._lock:
            if self._inflight > 0:
                self._inflight -= 1

    def get_metrics(self) -> dict[str, Any]:
        """返回限流器实时遥测快照，供 Prometheus 导出与在线诊断接口使用。"""
        return {
            "current_inflight": self._inflight,
            "max_global_inflight": self.max_global_inflight,
            "shed_threshold": self.shed_threshold,
            "total_admitted": self.total_admitted,
            "total_rejected": self.total_rejected,
            "total_shedded": self.total_shedded,
            "rejection_reasons": dict(self.rejection_reasons),
            "model_rpm_available": round(self.model_rpm_bucket.tokens, 2),
            "model_tpm_available": round(self.model_tpm_bucket.tokens, 2),
            "active_tenant_buckets": len(self._tenant_buckets),
            "redis_connected": bool(self.redis is not None),
            "redis_fallback_count": self.redis_fallback_count,
        }


def make_rate_limiter(*, redis_client: Any | None = None) -> MultiTierAgentRateLimiter:
    """构建接入 Redis（支持本地内存自动回退）的 ``MultiTierAgentRateLimiter`` 实例。"""
    if redis_client is None:
        redis_url = (
            os.getenv("RUNTIME_TASK_REDIS_URL", "").strip()
            or os.getenv("REDIS_URL", "").strip()
            or "redis://127.0.0.1:6379/0"
        )
        try:
            import redis.asyncio as aioredis

            redis_client = aioredis.from_url(
                redis_url,
                socket_timeout=1.0,
                socket_connect_timeout=1.0,
                decode_responses=True,
            )
        except Exception as exc:
            logger.warning(
                "Could not initialize Redis for rate limiter (will use in-memory): %s",
                exc,
            )
            redis_client = None

    return MultiTierAgentRateLimiter(
        redis_client=redis_client,
        tenant_rate_per_sec=float(os.getenv("AGENT_TENANT_RATE_PER_SEC", "0.2")),
        tenant_burst=int(os.getenv("AGENT_TENANT_BURST", "6")),
        model_rpm=int(os.getenv("AGENT_MODEL_RPM", "180")),
        model_tpm=int(os.getenv("AGENT_MODEL_TPM", "300000")),
        max_global_inflight=int(os.getenv("AGENT_MAX_GLOBAL_INFLIGHT", "35")),
        shed_threshold_ratio=float(os.getenv("AGENT_SHED_THRESHOLD_RATIO", "0.80")),
    )
