// Package ratelimit implements distributed Redis Lua sliding-window rate
// limiting and atomic attempt counters.
//
// 【架构定位】
// ratelimit 为 mojing-server 提供分布式限流与防暴力破解基础设施：
// 1. 基于 Redis Sorted Set + Lua 脚本实现精确滑动时间窗口限流（AllowSlidingWindow）与 Gin 中间件（Middleware）；
// 2. 基于 Redis INCR + PEXPIRE Lua 脚本提供原子固定窗口计数（IncrWithTTL / Clear），供认证模块统计连续登录失败次数；
// 3. 当 Redis 不可用时执行 Fail-Open 降级策略（放行请求并打点），保证核心业务可用性不被 Redis 抖动阻断。
package ratelimit

import (
	"context"
	"fmt"
	"log/slog"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
	"github.com/redis/go-redis/v9"

	"mojing-backend/internal/httpx"
)

// slidingWindowScript atomically prunes expired timestamps from a sorted set,
// counts active entries inside [now-windowMs, now], and inserts member if under
// capacity. Returns {allowed (1|0), remaining, retryAfterMs}.
// slidingWindowScript 在 Redis 单线程 Lua 沙箱内原子完成“淘汰过期请求 -> 统计窗口内请求数 -> 准入写入或计算重试等待时间”：
//   - KEYS[1]: 限流 ZSET 键名
//   - ARGV[1]: 当前毫秒时间戳 (now)
//   - ARGV[2]: 窗口长度毫秒数 (window)
//   - ARGV[3]: 窗口内最大允许请求数 (limit)
//   - ARGV[4]: 唯一成员标识 ("<nowMs>:<atomicSeq>")，防止同一毫秒并发请求因 member 相同在 ZADD 中互相覆盖漏计数
//
// 返回数组 {allowed (1或0), remaining (剩余配额), retry_ms (需等待毫秒数)}。
var slidingWindowScript = redis.NewScript(`
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
local count = redis.call('ZCARD', key)
if count < limit then
  redis.call('ZADD', key, now, member)
  redis.call('PEXPIRE', key, window)
  return {1, limit - count - 1, 0}
end

local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
local retry_ms = window
if oldest and #oldest >= 2 then
  local oldest_ts = tonumber(oldest[2])
  retry_ms = math.max(1000, window - (now - oldest_ts))
end
redis.call('PEXPIRE', key, window)
return {0, 0, retry_ms}
`)

// incrTTLScript increments a fixed-window counter and applies expiration on first
// increment.
// incrTTLScript 原子递增固定窗口计数器，并仅在首次递增（count == 1）时设置毫秒级过期时间 PEXPIRE，
// 避免常规“INCR + EXPIRE 两条命令非原子”导致进程崩溃产生永不过期死键的问题。
var incrTTLScript = redis.NewScript(`
local count = redis.call('INCR', KEYS[1])
if count == 1 then
  redis.call('PEXPIRE', KEYS[1], tonumber(ARGV[1]))
end
return count
`)

// rateLimitRequests 记录限流决策指标，按策略（policy）和结果（allowed/blocked/bypass/error）分维度统计。
var rateLimitRequests = promauto.NewCounterVec(prometheus.CounterOpts{
	Name: "mojing_ratelimit_requests_total",
	Help: "Rate limiter decisions partitioned by policy and outcome.",
}, []string{"policy", "decision"})

// Decision 表示单次限流判定结果。
type Decision struct {
	// Allowed 为 true 表示允许通过；false 表示触发限流拒绝。
	Allowed bool
	// Remaining 为当前窗口内剩余可用配额。
	Remaining int64
	// RetryAfter 当 Allowed=false 时，建议客户端至少等待的间隔（至少 1s）。
	RetryAfter time.Duration
}

// Limiter 封装分布式 Redis 限流器与原子计数器状态。
type Limiter struct {
	// rdb 为共享 Redis 客户端；为 nil 时所有判定自动退化为放行。
	rdb *redis.Client
	// prefix 为键前缀（含 DSN 派生命名空间，如 "mojing:rl:a1b2c3d4"），避免多环境键冲突。
	prefix string
	// seq 为进程内单调递增序列号，保证高并发同一毫秒内生成的 ZSET member 唯一。
	seq atomic.Uint64
}

// New 创建 Limiter 实例；prefix 会去除首尾空白及冒号，为空时默认使用 "mojing:rl"。
func New(rdb *redis.Client, prefix string) *Limiter {
	p := strings.Trim(strings.TrimSpace(prefix), ":")
	if p == "" {
		p = "mojing:rl"
	}
	return &Limiter{rdb: rdb, prefix: p}
}

// Enabled 报告限流器是否具备可用 Redis 连接。
func (l *Limiter) Enabled() bool { return l != nil && l.rdb != nil }

// AllowSlidingWindow 执行一次分布式滑动时间窗口限流判定：
// - policy: 策略名（如 "auth_public"），同时用于 Redis Key 与 Prometheus 标签；
// - subject: 限流维度主体（如客户端 IP 或用户 ID）；
// - limit / window: 窗口内允许的最大请求数与窗口时长。
// 设计要点：
// 1. 使用 context.WithoutCancel(ctx) + 1s 超时隔离外部请求取消影响，并限定 Redis 操作上界；
// 2. Redis 报错或返回格式异常时遵循 Fail-Open 原则放行，防止基础设施故障导致全站拒绝服务。
func (l *Limiter) AllowSlidingWindow(ctx context.Context, policy, subject string, limit int, window time.Duration) Decision {
	if limit <= 0 || window <= 0 {
		return Decision{Allowed: true}
	}
	if !l.Enabled() {
		rateLimitRequests.WithLabelValues(policy, "bypass").Inc()
		return Decision{Allowed: true, Remaining: int64(limit)}
	}
	key := fmt.Sprintf("%s:%s:%s", l.prefix, policy, subject)
	nowMs := time.Now().UnixMilli()
	// member 拼接单调原子序号，解决同毫秒多个请求 member 重复导致 ZSET 去重少记的问题。
	member := fmt.Sprintf("%d:%d", nowMs, l.seq.Add(1))
	rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), time.Second)
	defer cancel()

	res, err := slidingWindowScript.Run(rctx, l.rdb, []string{key},
		nowMs, window.Milliseconds(), limit, member).Slice()
	if err != nil {
		// Fail-Open：Redis 超时或异常时放行请求并记录 error 指标和告警日志。
		rateLimitRequests.WithLabelValues(policy, "error").Inc()
		slog.Default().WarnContext(rctx, "redis rate limit failed, failing open", "policy", policy, "err", err)
		return Decision{Allowed: true, Remaining: int64(limit)}
	}
	if len(res) < 3 {
		rateLimitRequests.WithLabelValues(policy, "error").Inc()
		return Decision{Allowed: true, Remaining: int64(limit)}
	}
	allowed := toInt64(res[0]) == 1
	remaining := toInt64(res[1])
	retryMs := toInt64(res[2])
	if !allowed {
		rateLimitRequests.WithLabelValues(policy, "blocked").Inc()
		return Decision{
			Allowed:    false,
			Remaining:  0,
			RetryAfter: time.Duration(retryMs) * time.Millisecond,
		}
	}
	rateLimitRequests.WithLabelValues(policy, "allowed").Inc()
	return Decision{Allowed: true, Remaining: remaining}
}

// IncrWithTTL atomically increments a counter scoped to ttl. Returns 0 when Redis
// is unavailable so callers degrade gracefully.
// IncrWithTTL 对指定逻辑 key 执行固定时间窗口原子自增（带首次 PEXPIRE），常用于密码错误锁定、短信频控计数。
// 当 Redis 未启用、ttl<=0 或命令失败时返回 0，调用方据此安全降级。
func (l *Limiter) IncrWithTTL(ctx context.Context, key string, ttl time.Duration) int64 {
	if !l.Enabled() || ttl <= 0 {
		return 0
	}
	rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), time.Second)
	defer cancel()
	n, err := incrTTLScript.Run(rctx, l.rdb, []string{l.prefix + ":" + key}, ttl.Milliseconds()).Int64()
	if err != nil {
		return 0
	}
	return n
}

// Clear 删除指定的计数器键（如登录成功后清零失败次数计数），内部使用 1 秒独立超时上下文。
func (l *Limiter) Clear(ctx context.Context, key string) {
	if !l.Enabled() || strings.TrimSpace(key) == "" {
		return
	}
	rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), time.Second)
	defer cancel()
	if err := l.rdb.Del(rctx, l.prefix+":"+key).Err(); err != nil {
		slog.WarnContext(ctx, "ratelimit clear failed", "key", key, "err", err)
	}
}

// Middleware enforces a Redis Lua sliding window rate limit on a Gin route group.
// Middleware 生成 Gin 路由限流中间件：
// - 默认使用 c.ClientIP() 作为限流主体，可通过 keyFn 自定义提取逻辑（如按用户 ID/手机号限流）；
// - 无论放行或拒绝，均向响应头写入标准 X-RateLimit-Limit 与 X-RateLimit-Remaining；
// - 超限时写入 Retry-After（向上/保底取整至至少 1 秒）并调用 httpx.RateLimitedJSON 返回 429 后中止链路。
func Middleware(l *Limiter, policy string, limit int, window time.Duration, keyFn func(*gin.Context) string) gin.HandlerFunc {
	return func(c *gin.Context) {
		if l == nil || !l.Enabled() {
			c.Next()
			return
		}
		subject := c.ClientIP()
		if keyFn != nil {
			if custom := strings.TrimSpace(keyFn(c)); custom != "" {
				subject = custom
			}
		}
		decision := l.AllowSlidingWindow(c.Request.Context(), policy, subject, limit, window)
		c.Header("X-RateLimit-Limit", strconv.Itoa(limit))
		c.Header("X-RateLimit-Remaining", strconv.FormatInt(decision.Remaining, 10))
		if !decision.Allowed {
			retrySec := int(decision.RetryAfter.Seconds())
			if retrySec < 1 {
				retrySec = 1
			}
			c.Header("Retry-After", strconv.Itoa(retrySec))
			httpx.RateLimitedJSON(c)
			c.Abort()
			return
		}
		c.Next()
	}
}

// toInt64 安全地将 Redis Lua 脚本返回的动态类型值（int64/int/string）转换为 int64。
func toInt64(v any) int64 {
	switch n := v.(type) {
	case int64:
		return n
	case int:
		return int64(n)
	case string:
		parsed, _ := strconv.ParseInt(n, 10, 64)
		return parsed
	default:
		return 0
	}
}
