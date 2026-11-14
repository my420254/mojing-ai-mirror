# `internal/skinanalysis` 模块文档（AI 测肤结果只读投影与卡片归一化）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/skinanalysis/handler.go)、[card.go](file:///home/yang/mojing/mojing-backend/internal/skinanalysis/card.go)

---

## 1. 模块职责与架构图

`internal/skinanalysis` 为微信小程序提供 AI 测肤结果的只读查询与卡片归一化接口（`/api/mojing/skin-analyses/*`），支持按“对话请求三元组”、“后台任务 ID”和“分析内容 ID”三种维度从下游 `skin_processor` 检索当前用户专属测肤报告。

```mermaid
flowchart LR
    MiniApp["微信小程序<br/>/api/mojing/skin-analyses/*"] --> SkinH["skinanalysis.Handler"]
    SkinH -->|"1. 提取 auth.Current(c).UserID"| UserScope["用户租户隔离"]
    UserScope -->|"2. upstream.Client"| SkinProc["下游 skin_processor 服务"]
    SkinProc -->|"3. 原始分析 JSON"| CardProj["card.go<br/>归一化 skin_analysis_result 卡片"]
    CardProj -->|"AppJSON"| MiniApp
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant MiniApp as 微信小程序
    participant SkinH as skinanalysis.Handler
    participant UpCli as upstream.Client(skin_processor)

    MiniApp->>SkinH: GET /skin-analyses/by-request 或 /by-task/:task_id 或 /:analysis_id
    SkinH->>SkinH: 绑定并校验必填参数 (notblank) 与 auth.Current(c).UserID
    SkinH->>UpCli: 请求 skin_processor 对应查询端点 (带 user_id 隔离)
    alt 上游返回 404
        UpCli-->>SkinH: SKIN_ANALYSIS_NOT_FOUND
    else 200 但卡片内容为空
        SkinH-->>MiniApp: AppJSON 返回 SKIN_ANALYSIS_CONTENT_NOT_FOUND
    else 有效结果
        SkinH->>SkinH: card.go 提取并归一化维度评分/肤龄/建议卡片
        SkinH-->>MiniApp: AppJSON 返回标准卡片结构
    end
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/skinanalysis/handler.go) | `Handler`, `New`, `Register`, `byRequest`, `byTask`, `detail` | 挂载三条查询路由并校验入参 |
| [card.go](file:///home/yang/mojing/mojing-backend/internal/skinanalysis/card.go) | `cardModel` 及多路径提取归一化函数 | 将 `skin_processor` 产出的异构测肤数据映射为统一前端模型 |

---

## 4. 结构体 / 类与字段参数详解

### `Register` 路由与错误码（[handler.go](file:///home/yang/mojing/mojing-backend/internal/skinanalysis/handler.go#L20-L54)）

| 路由 / 常量 | 说明 |
| :--- | :--- |
| `GET /skin-analyses/by-request` | 必填 `task_id`、`session_id`、`message_id`（`binding:"notblank"`） |
| `GET /skin-analyses/by-task/:task_id` | 按异步任务 ID 查询测肤卡片 |
| `GET /skin-analyses/:analysis_id` | 按分析记录主键查询详情 |
| `notFound` / `contentNotFound` | `SKIN_ANALYSIS_NOT_FOUND` / `SKIN_ANALYSIS_CONTENT_NOT_FOUND` |

---

## 5. 核心函数与方法逐一剖析

1. **`byRequest` / `byTask` / `detail`** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/skinanalysis/handler.go#L38-L55))
   - 所有查询均强制注入当前鉴权用户的 `UserID` 透传给 `skin_processor`，防止水平越权读取其他用户的面部检测隐私数据。
2. **`card.go` 归一化投影**
   - 兼容下游新旧卡片结构，确保即使存在空字段也不会返回 `nil` 切片给小程序导致前端渲染报错。

---

## 6. 设计原则与架构思路

- **CQRS 只读投影分离**：写侧（AI 测肤推理与持久化）完全在 `skin_processor` 与 `mojing_agent` 完成；`mojing-backend` 只做鉴权隔离、熔断代理与协议归一化投影。

---

## 7. 生产防坑指南

1. **区分“记录不存在”与“有效内容缺失”**：当任务虽落库但有效 `skin_analysis_result` 为空时返回 `SKIN_ANALYSIS_CONTENT_NOT_FOUND`，便于前端精准提示用户重新拍照测肤。

---

## 8. 高频面试八股关联

- **CQRS（读写职责分离）与 BFF（Backend For Frontend）层**：BFF 层不持有下游领域核心写逻辑，专注于鉴权聚合、协议裁剪与熔断保护。
