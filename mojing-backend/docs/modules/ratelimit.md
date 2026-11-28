# `internal/ratelimit` 模块文档（Redis Lua 滑动窗口限流与防爆破计数）

> 对应源码：[limiter.go](file:///home/yang/mojing/mojing-backend/internal/ratelimit/limiter.go)

---

## 1. 模块职责与架构图

`internal/ratelimit` 为 `mojing-server` 提供分布式限流与暴力破解防护能力：基于 Redis Sorted Set + Lua 脚本实现精确滑动时间窗口限流（`AllowSlidingWindow` & Gin `Middleware`），以及基于 `INCR` + 首次 `PEXPIRE` 的固定窗口原子计数器（`IncrWithTTL` / `Clear`），并在 Redis 不可用时执行 **Fail-Open** 降级放行。

```mermaid
flowchart LR
    ApiReq["入站请求<br/>(登录/短信/发消息)"] --> GinMW["ratelimit.Middleware"]
    GinMW --> KeyFunc["keyFn(c) 提取维度<br/>IP / Mobile / UserID"]
    KeyFunc --> SlidingLua["Redis Lua: slidingWindowScript<br/>ZREMRANGEBYSCORE + ZCARD + ZADD"]
    SlidingLua -->|"count < limit"| AllowPass["放行请求<br/>Remaining = limit - count - 1"]
    SlidingLua -->|"count >= limit"| Block429["拒绝请求<br/>写入 Retry-After / 业务限流错"]
    SlidingLua -->|"Redis 异常"| FailOpen["Fail-Open 降级放行<br/>metrics: decision=error/bypass"]
    AuthSvc["auth 登录失败防护"] --> IncrLua["Redis Lua: incrTTLScript<br/>INCR + count==1 时 PEXPIRE"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Client as 客户端
    participant MW as ratelimit.Middleware
    participant Limiter as ratelimit.Limiter
    participant RedisSrv as Redis(Lua沙箱)
    participant Metrics as Prometheus

    Client->>MW: 请求受限流保护的接口
    MW->>Limiter: AllowSlidingWindow(ctx, policy, key, limit, window)
    alt rdb == nil (旁路模式)
        Limiter->>Metrics: decision="bypass"
        Limiter-->>MW: Allowed=true
    else rdb != nil
        Limiter->>Limiter: 生成唯一 member = "<nowMs>:<atomicSeq>"
        Limiter->>RedisSrv: EVALSHA slidingWindowScript(key, now, windowMs, limit, member)
        alt Redis 返回 allowed=1
            Limiter->>Metrics: decision="allowed"
            Limiter-->>MW: Allowed=true, Remaining
        else Redis 返回 allowed=0
            Limiter->>Metrics: decision="blocked"
            Limiter-->>MW: Allowed=false, RetryAfter
            MW-->>Client: 拒绝请求（返回 Retry-After 或限流提示）
        else Redis 超时/报错
            Limiter->>Metrics: decision="error"
            Limiter-->>MW: Allowed=true (Fail-Open 放行)
        end
    end
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `slidingWindowScript` | `redis.Script` | [limiter.go](file:///home/yang/mojing/mojing-backend/internal/ratelimit/limiter.go#L40-L63) | ZSET 滑动窗口原子裁剪、计数、写入与 `RetryAfter` 计算 |
| `incrTTLScript` | `redis.Script` | [limiter.go](file:///home/yang/mojing/mojing-backend/internal/ratelimit/limiter.go#L69-L75) | 原子递增并在 `count == 1` 时设置毫秒过期时间 `PEXPIRE` |
| `rateLimitRequests` | Prometheus CounterVec | [limiter.go](file:///home/yang/mojing/mojing-backend/internal/ratelimit/limiter.go#L78-L81) | 按 `policy` 与 `decision`（`allowed`/`blocked`/`bypass`/`error`）打点 |
| `Decision` | 结构体 | [limiter.go](file:///home/yang/mojing/mojing-backend/internal/ratelimit/limiter.go#L84-L91) | 承载 `Allowed`、`Remaining`、`RetryAfter` 判定结果 |
| `Limiter` | 核心结构体 | [limiter.go](file:///home/yang/mojing/mojing-backend/internal/ratelimit/limiter.go#L94-L100+) | 持有 `rdb`、`prefix` 与进程内单调序列号 `seq atomic.Uint64` |

---

## 4. 结构体 / 类与字段参数详解

### `Decision` & `Limiter`

| 结构体 | 字段 | 类型 | 说明 |
| :--- | :--- | :--- | :--- |
| `Decision` | `Allowed` | `bool` | 是否准入 |
| `Decision` | `Remaining` | `int64` | 当前滑动窗口剩余配额 |
| `Decision` | `RetryAfter` | `time.Duration` | 触发限流后建议客户端等待的时间（通过窗口内最早一条记录与当前时间差值算出，保底 `1s`） |
| `Limiter` | `rdb` | `*redis.Client` | 共享 Redis 客户端（`nil` 时降级全放行） |
| `Limiter` | `prefix` | `string` | 含环境隔离命名空间的前缀，如 `mojing:rl:<ns>` |
| `Limiter` | `seq` | `atomic.Uint64` | 单进程原子自增序号，确保同一毫秒内的并发请求生成不同的 ZSET `member` |

---

## 5. 核心函数与方法逐一剖析

1. **`slidingWindowScript`（Lua 原子脚本）** ([L40-L63](file:///home/yang/mojing/mojing-backend/internal/ratelimit/limiter.go#L40-L63))
   - 第 1 步：`ZREMRANGEBYSCORE key -inf (now - window)` 清理滑出窗口的历史记录。
   - 第 2 步：`ZCARD key` 获取活跃请求数；若 `< limit`，执行 `ZADD` 写入当前成员并续期 `PEXPIRE`。
   - 第 3 步：若超限，通过 `ZRANGE key 0 0 WITHSCORES` 读取最早请求时间戳，精确计算窗口何时释放出新配额（`math.max(1000, window - (now - oldest_ts))`）。
2. **`incrTTLScript`（防死键计数）** ([L69-L75](file:///home/yang/mojing/mojing-backend/internal/ratelimit/limiter.go#L69-L75))
   - 在 Redis 单线程 Lua 中把 `INCR` 与首次 `PEXPIRE` 绑定为原子操作，供 `auth` 模块做密码/验证码错误次数锁定。

---

## 6. 设计原则与架构思路

- **Lua 原子性代替多条 RTT**：将“删旧记录 + 统计 + 写入 + 续期”合并为单次 Lua 执行，消除并发竞态（TOCTOU）并把网络 RTT 降为 1 次。
- **Fail-Open 高可用优先**：限流组件属于保护性旁路，当 Redis 故障或超时时主动降级放行并告警打点，绝不因限流器故障导致全站业务不可用。

---

## 7. 生产防坑指南

1. **同一毫秒 ZSET Member 覆盖 Bug**：如果直接用 `nowMs` 作为 ZSET 的 `member` 和 `score`，同一毫秒内到达的 10 个并发请求在 `ZADD` 中会互相覆盖只算 1 次！本模块通过拼接 `"<nowMs>:<atomicSeq>"` 彻底规避该经典坑。
2. **非原子 `INCR + EXPIRE` 死键坑**：若分两条命令执行且进程在 `INCR` 后崩溃，该键将永久无 TTL 导致用户被永久锁死；必须使用 Lua 在 `count == 1` 时原子设置 `PEXPIRE`。

---

## 8. 高频面试八股关联

- **四种限流算法对比**：固定窗口（临界突发双倍流量） vs **滑动时间窗口（ZSET 精确消除临界突刺）** vs 漏桶（恒定速率整形） vs 令牌桶（允许可控突发）。
- **Fail-Open vs Fail-Closed**：限流/缓存旁路通常选 Fail-Open（保核心可用性），鉴权/风控支付通常选 Fail-Closed（保安全底线）。
