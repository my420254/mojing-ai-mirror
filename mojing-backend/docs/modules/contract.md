# `internal/contract` 模块文档（全系统 HTTP / MQ / WS 契约测试与端到端回归套件）

> 对应源码（共 18 个测试文件 + `testdata/`）：[contract.go](file:///home/yang/mojing/mojing-backend/internal/contract/contract.go)、[fixtures.go](file:///home/yang/mojing/mojing-backend/internal/contract/fixtures.go)、[replay.go](file:///home/yang/mojing/mojing-backend/internal/contract/replay.go)、[auth.go](file:///home/yang/mojing/mojing-backend/internal/contract/auth.go)、[behavior.go](file:///home/yang/mojing/mojing-backend/internal/contract/behavior.go)、[chat.go](file:///home/yang/mojing/mojing-backend/internal/contract/chat.go)、[deepreport.go](file:///home/yang/mojing/mojing-backend/internal/contract/deepreport.go)、[devices.go](file:///home/yang/mojing/mojing-backend/internal/contract/devices.go)、[firmware.go](file:///home/yang/mojing/mojing-backend/internal/contract/firmware.go)、[license.go](file:///home/yang/mojing/mojing-backend/internal/contract/license.go)、[media.go](file:///home/yang/mojing/mojing-backend/internal/contract/media.go)、[realtime.go](file:///home/yang/mojing/mojing-backend/internal/contract/realtime.go)、[skinanalysis.go](file:///home/yang/mojing/mojing-backend/internal/contract/skinanalysis.go)、[skincarecabinet.go](file:///home/yang/mojing/mojing-backend/internal/contract/skincarecabinet.go)、[skindiary.go](file:///home/yang/mojing/mojing-backend/internal/contract/skindiary.go)、[skinphotos.go](file:///home/yang/mojing/mojing-backend/internal/contract/skinphotos.go)、[tasks.go](file:///home/yang/mojing/mojing-backend/internal/contract/tasks.go)、[upstream.go](file:///home/yang/mojing/mojing-backend/internal/contract/upstream.go)

---

## 1. 模块职责与架构图

`internal/contract` 是 `mojing-backend` 的黑盒/灰盒集成契约测试总成（由 `scripts/test_integration.sh` 驱动执行）。它在真实 PostgreSQL、Redis、Kafka（或内存/Fake 上游桩）环境下启动完整 `httpx.NewEngine` 路由树，逐域验证每个 API 的请求校验、响应信封、数据库状态机、并发幂等与跨端协议一致性。

```mermaid
flowchart TB
    Runner["scripts/test_integration.sh<br/>go test ./internal/contract/..."] --> Harness["contract.go & fixtures.go<br/>构建隔离测试 DB / Redis / Gin Engine"]
    Harness --> FakeUp["upstream.go<br/>httptest 伪下游桩服务器"]
    Harness --> Suites["15 个领域契约套件<br/>auth / chat / devices / tasks / ..."]
    Suites -->|"HTTP 调用 + AppJSON 断言"| Engine["完整 mojing-server 路由树"]
    Suites -->|"状态重放 / 乱序 / 幂等校验"| Replay["replay.go<br/>MQ 事件重放与状态机验证"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant TestRunner as test_integration.sh
    participant ContractMain as contract.go / fixtures.go
    participant RealInfra as Postgres/Redis/Kafka
    participant FakeUp as upstream.go(httptest)
    participant DomainSuite as 各领域契约用例

    TestRunner->>ContractMain: 启动集成测试包
    ContractMain->>RealInfra: 执行迁移、清理隔离数据并初始化依赖池
    ContractMain->>FakeUp: 启动伪下游 Python/TOS/Centrifugo 桩服务器
    loop 顺序或并行执行各业务契约文件
        DomainSuite->>ContractMain: 构造测试用户/设备/会话 Fixture
        DomainSuite->>RealInfra: 发起真实 HTTP 请求或投递 MQ 状态事件
        DomainSuite->>DomainSuite: 断言 AppJSON code、响应结构、DB 状态与幂等性
    end
```

---

## 3. 文件与组件清单

| 类别 | 文件列表 | 核心覆盖范围 |
| :--- | :--- | :--- |
| **测试基座** | `contract.go`, `fixtures.go`, `replay.go`, `upstream.go` | 引擎装配、用户/设备 Fixture 构建、MQ 状态事件重放与上游桩服务 |
| **认证与行为媒体** | `auth.go`, `behavior.go`, `media.go`, `realtime.go` | 注册登录刷新吊销、512KiB 埋点去重、预签名与稳定媒体、Centrifugo JWT |
| **对话与任务** | `chat.go`, `tasks.go` | 会话 CRUD、SSE 发送/决策卡确认/重放、任务查询/重试/取消/关闭 |
| **硬件生态** | `devices.go`, `firmware.go`, `license.go` | 配网、注册激活、MQTT 上下行、指令回执、OTA 升级、License 激活 |
| **美妆垂直域** | `skinanalysis.go`, `skincarecabinet.go`, `skindiary.go`, `skinphotos.go`, `deepreport.go` | 测肤卡片、化妆柜与 `/today` 编排、日记、面部裁剪与深度报告 |

---

## 4. 结构体 / 类与字段参数详解

- **测试隔离命名空间**：利用 `cache.NamespaceFromDSN` 与独立测试数据库 DSN，确保集成测试运行时绝不污染本地开发环境的 Redis 缓存键。
- **`testdata/`**：存放黄金样本 JSON、固件测试载荷与契约基准数据。

---

## 5. 核心函数与方法逐一剖析

1. **`replay.go`**
   - 专门验证 `status.Store` 在面对重复 `idempotency_key`、乱序 `progress` 序号、终态后迟到事件以及缺失 `result_id` 时的状态机收敛结果是否 100% 符合生产预期。
2. **`fixtures.go`**
   - 提供一键创建已登录用户（含有效 Bearer Token）、已注册激活设备与绑定关系的工厂方法，消除各业务测试文件中的样板代码。

---

## 6. 设计原则与架构思路

- **真数据库 + 真 Redis + 桩外部云**：持久化 SQL、唯一约束、`FOR UPDATE` 锁与 Redis Lua 限流全部跑在真实中间件上，只有第三方云/Python 外部进程使用 `httptest` 桩模拟，兼顾测试真实性与运行速度。

---

## 7. 生产防坑指南

1. **禁止在生产库跑契约测试**：运行 `test_integration.sh` 前必须确认指向专用测试库（如 `mojing_test`），防止测试清库逻辑误删开发数据。

---

## 8. 高频面试八股关联

- **测试金字塔与契约测试（Contract Testing）**：单元测试验证纯逻辑，契约/集成测试在真实数据库与 HTTP 边界上验证接口协议、SQL 语法与事务并发语义，是防止重构破坏前后端兼容的最强防线。
