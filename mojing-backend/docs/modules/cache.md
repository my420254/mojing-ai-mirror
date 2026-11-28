# `internal/cache` 模块文档（Cache-Aside、Singleflight 防击穿与分布式锁）

> 对应源码：[cache.go](file:///home/yang/mojing/mojing-backend/internal/cache/cache.go)

---

## 1. 模块职责与架构图

`internal/cache` 为 `mojing-backend` 提供高并发缓存旁路读取（Cache-Aside）与分布式短锁能力。它集成 **Singleflight 防缓存击穿**、**空值哨兵防缓存穿透**、**随机 TTL 抖动防缓存雪崩**、**基于 Postgres DSN 哈希的键空间隔离**以及基于 `bsm/redislock` 的可降级分布式锁。

```mermaid
flowchart TB
    Caller["业务调用<br/>GetOrLoadJSON[T]"] --> HitCheck{"1. 查 Redis"}
    HitCheck -->|"命中 JSON"| ReturnOK["反序列化返回<br/>outcome=hit"]
    HitCheck -->|"命中 __MOJING_NULL__"| ReturnNull["返回 ErrNotFound<br/>outcome=null_hit（防穿透）"]
    HitCheck -->|"未命中 / 异常"| SFGroup["2. singleflight.Do(fullKey)<br/>合并同进程并发回源"]
    SFGroup --> DoubleCheck{"组内二次查 Redis"}
    DoubleCheck -->|"已由前人回填"| ReturnOK
    DoubleCheck -->|"仍未命中"| LoadDB["3. 回源查 PostgreSQL"]
    LoadDB -->|"不存在"| SetNull["写空值哨兵 30s+抖动"]
    LoadDB -->|"存在"| SetVal["写 JSON + jitteredTTL<br/>(防雪崩)"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant ReqA as 并发请求A
    participant ReqB as 并发请求B
    participant CacheStore as cache.Store
    participant RedisSrv as Redis
    participant PgDB as PostgreSQL

    Note over ReqA,PgDB: 场景一：热点 Key 失效瞬间并发回源（Singleflight 合并）
    ReqA->>CacheStore: GetOrLoadJSON(key)
    ReqB->>CacheStore: GetOrLoadJSON(key)
    CacheStore->>RedisSrv: GET fullKey (未命中)
    CacheStore->>CacheStore: singleflight.Group.Do(fullKey) 合并 A 和 B
    CacheStore->>PgDB: 仅发起 1 次回源查询
    PgDB-->>CacheStore: 返回数据（或 ErrNotFound）
    CacheStore->>RedisSrv: SET fullKey value EX (baseTTL + randomJitter)
    CacheStore-->>ReqA: 共享返回同一结果
    CacheStore-->>ReqB: 共享返回同一结果

    Note over ReqA,PgDB: 场景二：分布式锁与 Redis 故障降级
    ReqA->>CacheStore: ObtainLock(ctx, lockKey, ttl)
    alt Redis 正常且抢锁成功
        CacheStore-->>ReqA: 返回 Lock 句柄（需 defer Release）
    else 锁被他人持有
        CacheStore-->>ReqA: 返回 ErrLockContended
    else Redis 故障超时
        CacheStore-->>ReqA: 降级放行（outcome=fallback），由 DB 唯一约束/行锁兜底
    end
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `nullSentinel` | 常量 (`"__MOJING_NULL__"`) | [cache.go](file:///home/yang/mojing/mojing-backend/internal/cache/cache.go#L35) | 缓存空值哨兵标记，防止恶意查询不存在 ID 击穿 DB |
| `cacheRequests` | Prometheus CounterVec | [cache.go](file:///home/yang/mojing/mojing-backend/internal/cache/cache.go#L39-L42) | 按 `cache` 业务名与 `outcome` 打点监控命中率 |
| `distributedLocks` | Prometheus CounterVec | [cache.go](file:///home/yang/mojing/mojing-backend/internal/cache/cache.go#L45-L48) | 按 `lock` 与 `outcome`（`acquired`/`contended`/`fallback`）打点 |
| `ErrLockContended` | 哨兵错误 | [cache.go](file:///home/yang/mojing/mojing-backend/internal/cache/cache.go#L52) | 表示分布式锁已被其他协程/实例占用 |
| `Store` | 核心结构体 | [cache.go](file:///home/yang/mojing/mojing-backend/internal/cache/cache.go#L56-L69) | 封装 Redis 客户端、`redislock.Client`、前缀、`singleflight.Group` 与 `ioTimeout` |
| `NamespaceFromDSN` | 导出函数 | [cache.go](file:///home/yang/mojing/mojing-backend/internal/cache/cache.go#L77-L89) | 对 Postgres DSN 的 `Host + Path` 做 SHA-256 取前 8 位十六进制作为环境隔离前缀 |
| `New` | 构造函数 | [cache.go](file:///home/yang/mojing/mojing-backend/internal/cache/cache.go#L94+) | 初始化带 `1500ms` IO 超时和 `30s` 空值基础 TTL 的 Store |

---

## 4. 结构体 / 类与字段参数详解

### `Store` 字段

| 字段 | 类型 | 默认值 / 说明 |
| :--- | :--- | :--- |
| `rdb` | `*redis.Client` | 为 `nil` 时退化为纯旁路透传模式 |
| `locker` | `*redislock.Client` | 基于 Redis `SET NX PX` + Lua 安全释放的分布式锁 |
| `prefix` | `string` | 形如 `mojing:<ns>:` |
| `nullTTL` | `time.Duration` | 默认 `30s`（回写时附加随机抖动） |
| `group` | `singleflight.Group` | 合并同进程并发回源请求 |
| `ioTimeout` | `time.Duration` | 默认 `1500ms`，防止 Redis 慢查询长期挂死接口 |

---

## 5. 核心函数与方法逐一剖析

1. **`NamespaceFromDSN(dsn string) string`** ([L77-L89](file:///home/yang/mojing/mojing-backend/internal/cache/cache.go#L77-L89))
   - 仅取 `url.Parse` 后的 `u.Host + u.Path` 做哈希，刻意忽略连接账号密码或 `sslmode` 参数差异，确保同一业务库的多副本共享同一份缓存，同时隔离测试库与生产库。
2. **`GetOrLoadJSON[T]`（泛型 Cache-Aside 读取）**
   - 集成“先读 Redis -> 未命中进 Singleflight -> 组内二次读 Redis -> 回源 DB -> 按结果写数据或空值哨兵（均带随机 TTL 抖动）”。
3. **`Delete`（Pipeline 批量失效）**
   - 修改 DB 后通过 Redis Pipeline 批量删除多个相关缓存键，把多次网络往返压缩为 1 次 RTT。
4. **`ObtainLock`（可降级分布式锁）**
   - 抢锁成功返回锁句柄；遇到竞争返回 `ErrLockContended`；若 Redis 网络异常则记录 `fallback` 指标并允许上层继续由数据库唯一键/行锁兜底，避免缓存挂了全站写操作瘫痪。

---

## 6. 设计原则与架构思路

- **缓存三大经典问题一站式防御**：Singleflight 防击穿、空值哨兵防穿透、随机 TTL 抖动防雪崩。
- **有界 IO 超时**：所有 Redis 操作均派生 `1500ms` 子超时上下文，绝不让辅助缓存拖垮核心数据库事务。

---

## 7. 生产防坑指南

1. **Singleflight 内的错误传递与超时控制**：不要把首个请求的短生命周期 `ctx` 直接透传给 DB 回源查询，否则首个请求客户端取消会导致同一 Singleflight 组内所有等待请求连带失败。
2. **缓存与 DB 最终一致性**：更新数据时遵循“先更新 DB，再删缓存（Cache-Aside）”并配合合理 TTL 兜底，避免先删缓存后并发读回填脏数据。

---

## 8. 高频面试八股关联

- **缓存穿透 / 击穿 / 雪崩成因与解法**：穿透（布隆过滤器 / 空值哨兵）、击穿（Singleflight / 互斥锁 / 热点永不过期）、雪崩（TTL 随机抖动 / 多级缓存 / 熔断降级）。
- **分布式锁安全性**：加锁带唯一随机 Value 与自动过期防死锁；解锁用 Lua 校验 Value 原子删除防止误删他人锁（`bsm/redislock` 内部已实现）。
