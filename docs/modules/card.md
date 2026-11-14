# `internal/card` 模块文档（版本化功能卡片契约、构建器与决策状态机）

> 对应源码：[card.go](file:///home/yang/mojing/mojing-backend/internal/card/card.go)、[business_event.go](file:///home/yang/mojing/mojing-backend/internal/card/business_event.go)

---

## 1. 模块职责与架构图

`internal/card` 定义了在 `mojing_agent` 对话流、PostgreSQL（`chat_messages` / `backend_tasks`）与微信小程序 UI 之间共享的版本化“功能卡片（Function Card）”契约，负责 Schema 校验、64 KiB 体积限制、深拷贝脱离（`Normalize`）、标准化任务/结果卡构造、业务事件转换以及交互决策卡单次确认状态机。

```mermaid
flowchart LR
    AgentEvt["mojing_agent<br/>business_event / card JSON"] -->|"FromBusinessEvent()"| CardNorm["card.Normalize()<br/>64 KiB 限制 + 枚举白名单"]
    StatusStore["status.Store"] -->|"TaskCard() / ResultCard()"| CardNorm
    ChatSend["chat.sendMessage"] -->|"ApplySelection()"| DecisionFSM["决策卡单次确认状态机<br/>(防重复点击)"]
    TasksAct["tasks.action"] -->|"Dismissed() 判断"| DismissGuard["已关闭失败卡保留规则"]
    CardNorm --> PgJSONB["PostgreSQL<br/>card_json JSONB"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Caller as chat / status / tasks
    participant CardMod as internal/card
    participant PgDB as PostgreSQL(JSONB)

    Note over Caller,PgDB: 场景一：卡片标准化与体积校验
    Caller->>CardMod: Normalize(rawCardMap)
    CardMod->>CardMod: json.Marshal 检查长度 <= 64 KiB
    CardMod->>CardMod: 反序列化为独立 map（与入参完全解耦）
    CardMod->>CardMod: 校验 schema_version="1"、card_kind、variant、source_kind、action_type
    CardMod-->>Caller: 返回规范化 map[string]any

    Note over Caller,PgDB: 场景二：决策卡单次确认（ApplySelection）
    Caller->>CardMod: ApplySelection(cardMap, optionID)
    alt 尚未确认过
        CardMod-->>Caller: 写入 selected_option_id 并锁定为已确认态
    else 已被确认过其他选项
        CardMod-->>Caller: 拒绝二次篡改，返回冲突错误
    end
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [card.go](file:///home/yang/mojing/mojing-backend/internal/card/card.go) | `SchemaVersion`, `MaxBytes`, `Normalize`, `TaskCard`, `ResultCard`, `ApplySelection`, `Dismissed` | 卡片枚举白名单、64 KiB 上限、标准化构造与决策确认状态机 |
| [business_event.go](file:///home/yang/mojing/mojing-backend/internal/card/business_event.go) | `FromBusinessEvent` | 将智能体流中产出的结构化业务事件实时投影为标准化前端卡片 |

---

## 4. 结构体 / 类与字段参数详解

### 核心契约枚举（[card.go](file:///home/yang/mojing/mojing-backend/internal/card/card.go#L16-L41)）

| 约束项 | 允许值 / 上限 | 说明 |
| :--- | :--- | :--- |
| `SchemaVersion` | `"1"` | 卡片契约版本号 |
| `MaxBytes` | `64 * 1024`（64 KiB） | 单张卡片序列化体积上限，防 JSONB 膨胀 |
| `cardKinds` | `info`, `decision`, `task`, `result` | 信息卡、决策确认卡、任务进度卡、结果跳转卡 |
| `cardVariants` | `default`, `summary_collapsed`, `result_collapsed` | 卡片前端展开/折叠形态 |
| `sourceKinds` | `system`, `deep_report`, `skin_diary`, `skincare_cabinet` | 来源业务域 |
| `actionTypes` | `acknowledge`, `select`, `view_progress`, `view_result`, `retry`, `cancel`, `dismiss` | 卡片按钮动作类型 |

---

## 5. 核心函数与方法逐一剖析

1. **`Normalize(value any)`** ([card.go](file:///home/yang/mojing/mojing-backend/internal/card/card.go#L46-L55+))
   - 通过 `Marshal -> 校验 64 KiB -> Unmarshal -> 校验枚举 -> 二次体积复核` 返回全新深拷贝 `map[string]any`，确保后续修改不会意外篡改调用方的原始引用对象。
2. **`TaskCard` & `ResultCard`**
   - 统一生成带 `task:<taskID>` 唯一 ID、进度百分比、重试按钮状态和结果跳转动作的标准化卡片，被 `status.Store.fallbackCard` 与 `business_event.go` 复用。

---

## 6. 设计原则与架构思路

- **契约与排版解耦**：后端仅定义和校验语义结构（如 `card_kind`、`source_kind`、`primary_action`），不硬编码前端像素样式，允许小程序端独立迭代 UI 视觉。

---

## 7. 生产防坑指南

1. **JSONB 体积膨胀风险**：若不限制单张卡片在 `64 KiB` 以内，上游误把整篇深度报告原文塞进卡片字段会拖慢聊天列表分页查询并撑大 WAL 日志。

---

## 8. 高频面试八股关联

- **前后端 Server-Driven UI（SDUI）契约设计**：通过版本化 `schema_version` + 有限动作枚举（`action_type`）让服务端安全驱动动态卡片交互。
