# `internal/behavior` 模块文档（前端用户行为埋点批量校验与幂等入库）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/behavior/handler.go)、[validate.go](file:///home/yang/mojing/mojing-backend/internal/behavior/validate.go)、[batch.go](file:///home/yang/mojing/mojing-backend/internal/behavior/batch.go)

---

## 1. 模块职责与架构图

`internal/behavior` 实现微信小程序/App 端用户行为埋点的批量采集接口 `POST /api/v1/app-events/batch`。它采用“入口请求体限流（512 KiB） -> 逐条延迟解码隔离校验 -> `pgx.Batch` 管线幂等批量入库”三段式架构，确保单条脏埋点不会污染或拖垮同批次其余合法事件。

```mermaid
flowchart LR
    MiniApp["小程序/App<br/>批量埋点 JSON"] --> LimitMW["limitRequestBody 中间件<br/>http.MaxBytesReader (512 KiB)"]
    LimitMW -->|"超限"| Err413["HTTP 413 Request Entity Too Large"]
    LimitMW -->|"通过"| BatchHandler["behavior.batch Handler"]
    BatchHandler -->|"auth.Current(c)"| SvcBatch["Service.Batch(ctx, userID, traceID, rawEvents)"]
    SvcBatch --> ValidateLoop["逐条 json.RawMessage 解析<br/>validate.go Schema 校验"]
    ValidateLoop -->|"非法单条"| RejectedList["记入 rejected 列表（不阻断合法条）"]
    ValidateLoop -->|"合法事件集"| PgxBatch["pgx.Batch 管线<br/>INSERT ... ON CONFLICT (event_id) DO NOTHING"]
    PgxBatch --> StatsResp["返回 accepted_count / duplicate_count / rejected"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Client as 小程序/App
    participant LimitMW as limitRequestBody中间件
    participant Handler as behavior.batch
    participant Service as behavior.Service
    participant PgDB as PostgreSQL(pgx.Batch)

    Client->>LimitMW: POST /api/v1/app-events/batch (events JSON)
    LimitMW->>LimitMW: io.ReadAll(MaxBytesReader(..., 512 KiB))
    alt 请求体超过 512 KiB
        LimitMW-->>Client: 立即中止返回 HTTP 413
    else 大小合法
        LimitMW->>LimitMW: 重写 c.Request.Body 为内存 Reader
        LimitMW->>Handler: c.Next()
        Handler->>Service: Batch(ctx, user.UserID, X-Trace-Id, body.Events)
        loop 遍历每条 json.RawMessage
            Service->>Service: 独立反序列化与字段/时间/枚举校验
        end
        Service->>PgDB: SendBatch(ctx, pgx.Batch) 执行 INSERT ON CONFLICT DO NOTHING
        PgDB-->>Service: 返回每条 RowsAffected() (1=新增, 0=重复幂等)
        Service-->>Client: AppJSON 返回 accepted_count, duplicate_count, rejected
    end
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/behavior/handler.go) | `Register`, `batch`, `limitRequestBody`, `appBehaviorMaxBodyBytes` | 挂载 `/v1/app-events/batch`、512 KiB 请求体限制与认证用户上下文提取 |
| [validate.go](file:///home/yang/mojing/mojing-backend/internal/behavior/validate.go) | 单条事件 Schema 解析与业务合法性校验函数 | 校验 `event_id`、`event_name`、时间戳、属性大小上限等 |
| [batch.go](file:///home/yang/mojing/mojing-backend/internal/behavior/batch.go) | `Service`, `Batch` | 使用 `pgx.Batch` 管线批量执行幂等插入并汇总统计结果 |

---

## 4. 结构体 / 类与字段参数详解

### `batchBody` & `limitRequestBody`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/behavior/handler.go#L22-L74)）

| 符号 / 常量 | 类型 / 值 | 说明 |
| :--- | :--- | :--- |
| `appBehaviorMaxBodyBytes` | `512 * 1024`（512 KiB） | 单次批量埋点请求体硬上限，防恶意大报文 OOM |
| `batchBody.Events` | `[]json.RawMessage` | 延迟反序列化单条事件，确保单条 JSON 语法/字段错误不会使整批 `ShouldBindJSON` 失败 |

---

## 5. 核心函数与方法逐一剖析

1. **`limitRequestBody(c *gin.Context)`** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/behavior/handler.go#L58-L74))
   - 用 `http.MaxBytesReader(c.Writer, c.Request.Body, 512*1024)` 包装原始流；捕获 `*http.MaxBytesError` 时精准返回 `HTTP 413`；读完后用 `io.NopCloser(bytes.NewReader(body))` 放回 `c.Request.Body` 供下游 Gin `ShouldBindJSON` 再次读取。
2. **`Service.Batch(...)`**
   - 第一阶段逐条解析和校验 `[]json.RawMessage`，把不合规项收入 `rejected`（包含索引与原因），仅把合法事件推入 `pgx.Batch`。
   - 第二阶段利用 `pgx.Batch` 在单次数据库网络往返（Pipeline）中批量发送 `INSERT ... ON CONFLICT (event_id) DO NOTHING`，根据 `tag.RowsAffected()` 精确区分 `accepted_count` 与 `duplicate_count`。

---

## 6. 设计原则与架构思路

- **Partial Success（部分成功隔离）**：客户端埋点常因网络重传或版本兼容出现个别异常事件，采用 `json.RawMessage` 延迟解析可让合法埋点 100% 落库，同时向客户端返回精确的 `rejected` 明细。
- **Pipeline 批量写入降 RTT**：用 `pgx.Batch` 替代逐条 SQL `Exec`，在保持每条 `RowsAffected()` 精确反馈的同时显著降低数据库往返延迟。

---

## 7. 生产防坑指南

1. **`MaxBytesReader` 读流后必须回填 `Body`**：中间件一旦调用 `io.ReadAll`，`c.Request.Body` 流指针已耗尽，若不重新赋值为 `io.NopCloser(bytes.NewReader(body))`，后续 Handler 绑定 JSON 时会报 `EOF`。
2. **弱网重传幂等去重**：客户端上报超时重试必然带来重复 `event_id`，依赖数据库唯一索引 + `ON CONFLICT DO NOTHING` 比“先查后插”少一半 RTT 且绝对并发安全。

---

## 8. 高频面试八股关联

- **`pgx.Batch` Pipeline 原理**：利用 PostgreSQL Wire Protocol 的流水线特性，客户端一次性发送多条 Parse/Bind/Execute 消息而不等待每条返回，大幅减少网络 RTT。
- **HTTP 请求体防 OOM 防护**：为什么不能仅检查 `Content-Length` 头（可能缺失或分块传输 `Transfer-Encoding: chunked`），而必须使用 `http.MaxBytesReader`。
