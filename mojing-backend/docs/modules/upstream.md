# `internal/upstream` 模块文档（下游 Python 内容服务防腐层、熔断器与多路径解析）

> 对应源码：[client.go](file:///home/yang/mojing/mojing-backend/internal/upstream/client.go)、[read.go](file:///home/yang/mojing/mojing-backend/internal/upstream/read.go)

---

## 1. 模块职责与架构图

`internal/upstream` 是 `mojing-backend` 调用 5 个下游 Python 领域内容服务（`skin_processor`、`skin_diary`、`skin_vault`、`deep_research`、`skin_photo_processor`）的统一 HTTP 代理与防腐层，集成 `sony/gobreaker` 服务级熔断保护、脱敏错误码映射、Prometheus 监控与基于 `gjson.Result` 的多版本字段兼容读取。

```mermaid
flowchart LR
    Domains["美妆业务域<br/>skinanalysis / skincarecabinet /<br/>skindiary / skinphoto / deepreport"] --> UpClient["upstream.Client"]
    UpClient -->|"sony/gobreaker"| CB["熔断器<br/>(仅统计网络失败/5xx, 忽略 4xx)"]
    CB -->|"闭合/半开"| RestyHTTP["resty HTTP 客户端"]
    CB -->|"断开"| FastFail["快速失败<br/>outcome=circuit_open"]
    RestyHTTP --> PySvc["下游 Python 微服务"]
    PySvc -->|"JSON"| GjsonRead["read.go<br/>gjson 多路径候选兼容读取"]
    UpClient --> PromMetrics["Prometheus 指标<br/>requests / latency / circuitState"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant BizHandler as 美妆领域Handler
    participant UpCli as upstream.Client
    participant Breaker as gobreaker熔断器
    participant PySvc as Python下游服务

    BizHandler->>UpCli: GetJSON / PostJSON / GetFirst
    UpCli->>Breaker: Execute(reqFn)
    alt 熔断器处于 Open 状态
        Breaker-->>UpCli: 返回 ErrOpenState (不发起网络请求)
        UpCli->>UpCli: 记录 outcome=circuit_open，脱敏返回服务不可用错
    else 熔断器闭合或半开
        UpCli->>PySvc: 发送 HTTP 请求 (携带 X-User-Id / X-Trace-Id)
        alt 网络超时 或 HTTP 5xx
            PySvc-->>Breaker: 计入失败次数（达到阈值触发熔断 Open）
            UpCli-->>BizHandler: 脱敏映射为 httpx.Unavailable（不泄漏内网 IP）
        else HTTP 404
            PySvc-->>Breaker: 业务未找到，不计入熔断失败
            UpCli-->>BizHandler: 返回 notFoundCode 业务错误
        else HTTP 200 合法 JSON
            PySvc-->>UpCli: 返回响应体
            UpCli-->>BizHandler: 返回 gjson.Result 供 read.go 灵活解析
        end
    end
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [client.go](file:///home/yang/mojing/mojing-backend/internal/upstream/client.go) | `Client`, `New`, `Configured`, `GetJSON`, `PostJSON`, `GetFirst`, `requests`, `latency`, `circuitState` | 统一 HTTP 请求发送、熔断器封装、错误收敛与 Prometheus 打点 |
| [read.go](file:///home/yang/mojing/mojing-backend/internal/upstream/read.go) | 基于 `gjson.Result` 的多路径读取与字符串嵌套 JSON 解析辅助函数 | 兼容历史版本 `snake_case`/`camelCase` 与双重转义 JSON 字符串 |

---

## 4. 结构体 / 类与字段参数详解

### Prometheus 观测指标（[client.go](file:///home/yang/mojing/mojing-backend/internal/upstream/client.go#L39-L55)）

| 指标名 | 类型 | 标签与含义 |
| :--- | :--- | :--- |
| `mojing_upstream_requests_total` | `CounterVec` | `service` + `outcome`（`ok`/`not_found`/`bad_status`/`bad_json`/`unreachable`/`circuit_open`） |
| `mojing_upstream_request_duration_seconds` | `HistogramVec` | `service` 维度调用延迟直方图 |
| `mojing_upstream_circuit_state` | `GaugeVec` | 熔断器状态：`0=closed`、`1=half_open`、`2=open` |

---

## 5. 核心函数与方法逐一剖析

1. **精准熔断规则（只熔断故障，不熔断业务 4xx）**
   - 下游返回 `404 Not Found` 或 `422 Unprocessable Entity`（例如无人脸）属于正常业务语义，**绝不计入 `gobreaker` 失败统计**；仅网络超时、连接拒绝、非法的响应格式与 `5xx` 才触发熔断计数。
2. **`GetFirst` 多端点降级探测**
   - 先请求新版 REST 端点（如 `/render-views`），若返回 `404` 自动无缝回退旧版兼容端点（如 `/service-contents`），实现上下游独立滚动升级。
3. **内网地址零泄漏**
   - 当 `resty` 报错 `dial tcp 10.x.x.x:8080: connect: connection refused` 时，原始错误仅记录在服务端日志中，向前端返回统一脱敏 `httpx.Error`。

---

## 6. 设计原则与架构思路

- **防腐层（ACL）隔离异构演进**：下游 Python 服务历经多轮迭代存在字段命名不统一或嵌套转义 JSON 字符串的情况，通过 `gjson.Result` + `read.go` 在边缘统一洗平，不让脏结构渗透进 Go 业务代码。

---

## 7. 生产防坑指南

1. **4xx 误触发熔断雪崩**：若直接用默认 `gobreaker` 判断 `err != nil` 就记失败，恶意用户批量请求不存在的 ID（404）或传无效图（422）就能把整个下游服务熔断拉闸；务必在 `IsSuccessful` 中排除 4xx。

---

## 8. 高频面试八股关联

- **熔断器三态流转（Closed -> Open -> Half-Open）**：失败率/连续失败达阈值进入 Open 快速失败保护下游；经过冷却期（Timeout）放行少量探针进入 Half-Open，成功则恢复 Closed，失败则重回 Open。
