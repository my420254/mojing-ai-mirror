# `internal/skincarecabinet` 模块文档（个人化妆柜 CRUD、拍照 AI 识品与今日护肤方案编排）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/skincarecabinet/handler.go)、[product.go](file:///home/yang/mojing/mojing-backend/internal/skincarecabinet/product.go)、[today.go](file:///home/yang/mojing/mojing-backend/internal/skincarecabinet/today.go)、[errors.go](file:///home/yang/mojing/mojing-backend/internal/skincarecabinet/errors.go)

---

## 1. 模块职责与架构图

`internal/skincarecabinet` 为微信小程序提供 `/api/mojing/skincare-cabinet/*` 个人化妆柜管理能力：常规产品 CRUD、分类聚合、拍照 AI 识品（独立 180 秒长超时客户端）对接下游 `skin_vault`；“今日护肤方案”（`/today`）则同时编排 `skin_diary`（获取当日早晚护理方案）与 `skin_vault`（批量反查柜内关联产品并校验过期/可用性/版本漂移）。

```mermaid
flowchart TB
    MiniApp["微信小程序<br/>/skincare-cabinet/*"] --> CabH["skincarecabinet.Handler"]
    CabH -->|"常规 CRUD / 批量查询"| VaultCli["upstream.Client (skin_vault)"]
    CabH -->|"拍照 AI 识品<br/>180s 超时 / 9MiB 限制"| RecogCli["recognize resty.Client"]
    CabH -->|"/today 编排"| DiaryCli["upstream.Client (skin_diary)"]
    DiaryCli -->|"1. 获取今日方案"| TodayMerge["today.go 聚合校验<br/>过期/库存/版本漂移标记"]
    VaultCli -->|"2. 批量反查产品详情"| TodayMerge
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant MiniApp as 微信小程序
    participant CabH as skincarecabinet.Handler
    participant DiarySvc as skin_diary
    participant VaultSvc as skin_vault

    Note over MiniApp,VaultSvc: 场景一：获取今日早晚护肤方案 (/today)
    MiniApp->>CabH: GET /skincare-cabinet/today
    CabH->>CabH: 按 loc (Asia/Shanghai) 计算当日日期
    CabH->>DiarySvc: 查询当日有效护理方案
    DiarySvc-->>CabH: 返回早/晚步骤及引用 product_id 列表
    CabH->>VaultSvc: 批量反查柜内对应产品当前详情
    VaultSvc-->>CabH: 返回产品状态（是否删除、是否过期、最新版本号）
    CabH->>CabH: today.go 合并视图并标注异常/过期产品状态
    CabH-->>MiniApp: AppJSON 返回今日护肤方案

    Note over MiniApp,VaultSvc: 场景二：拍照 AI 识品
    MiniApp->>CabH: POST /skincare-cabinet/recognize (图片表单/URL)
    CabH->>VaultSvc: 通过 recognize 客户端 (180s 超时) 请求视觉模型识别
    VaultSvc-->>CabH: 返回产品名称/品牌/成分识别结果
    CabH-->>MiniApp: AppJSON 返回识别结果
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/skincarecabinet/handler.go) | `Handler`, `New`, `NewWithRecognizeBase`, 路由挂载 | 聚合 `vault`/`diary`/`loc` 与 180s 专用 `recognize` 客户端 |
| [product.go](file:///home/yang/mojing/mojing-backend/internal/skincarecabinet/product.go) | 化妆柜产品 CRUD、分类计数与字段归一化函数 | 将 `skin_vault` 产品字段统一为前端期望模型 |
| [today.go](file:///home/yang/mojing/mojing-backend/internal/skincarecabinet/today.go) | 今日早晚护肤方案跨服务编排与产品可用性校验 | 关联 `skin_diary` 方案与 `skin_vault` 库存并标记过期/漂移 |
| [errors.go](file:///home/yang/mojing/mojing-backend/internal/skincarecabinet/errors.go) | 下游错误码映射 | 将 `skin_vault` 错误码规范化为小程序业务码 |

---

## 4. 结构体 / 类与字段参数详解

### `Handler`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/skincarecabinet/handler.go#L29-L36)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `vault` | `*upstream.Client` | `skin_vault` 常规 CRUD 与批量查询客户端 |
| `diary` | `*upstream.Client` | `skin_diary` 客户端（用于 `/today`） |
| `loc` | `*time.Location` | 业务日历时区（默认 `Asia/Shanghai`），确保跨零点“今日”日期准确 |
| `recognize` | `*resty.Client` | 独立长超时客户端（`180s` 超时、`9 MiB` 响应限制），专供视觉大模型识品 |

---

## 5. 核心函数与方法逐一剖析

1. **`NewWithRecognizeBase`** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/skincarecabinet/handler.go#L51-L55+))
   - 为拍照 AI 识品单独隔离 `180s` 超时客户端，既能容纳大模型视觉分析+联网检索耗时，又不会把普通 CRUD 接口的超时拉长导致雪崩。
2. **`today.go` 跨服务聚合**
   - 先从 `skin_diary` 取当日方案，再提取所有关联 `product_id` 一次性向 `skin_vault` 批量查询（避免 N+1 HTTP 调用），最后逐项核对产品是否被用户删掉、是否已过保质期或发生版本漂移。

---

## 6. 设计原则与架构思路

- **慢接口隔离（Bulkhead 舱壁隔离思想）**：把耗时极长的视觉大模型识品（180s）与常规短平快 CRUD（10s）拆分到独立 HTTP 客户端实例，互不干扰。
- **批量反查防 N+1**：`/today` 方案可能包含 5~10 个护肤步骤，批量查询一次即可完成全部产品状态核验。

---

## 7. 生产防坑指南

1. **时区影响“今日方案”**：若服务器运行在 UTC 时区而直接用 `time.Now()`，每天早上 00:00~08:00（北京时间）查到的“今日”会变成昨天；必须使用注入的 `h.loc`（`Asia/Shanghai`）。

---

## 8. 高频面试八股关联

- **舱壁隔离模式（Bulkhead Pattern）**：按业务耗时/重要性隔离线程池、连接池或超时客户端，防止慢接口耗尽资源拖垮核心快接口。
- **API 聚合层的 N+1 查询优化**：循环内逐个调用下游服务是微服务性能杀手，应改为收集 ID 列表后批量查询并在内存 Join。
