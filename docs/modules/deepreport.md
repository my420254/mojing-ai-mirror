# `internal/deepreport` 模块文档（深度护肤报告阅读、成长曲线、历史降级与重生成）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/deepreport/handler.go)、[project.go](file:///home/yang/mojing/mojing-backend/internal/deepreport/project.go)、[unavailable.go](file:///home/yang/mojing/mojing-backend/internal/deepreport/unavailable.go)

---

## 1. 模块职责与架构图

`internal/deepreport` 为微信小程序提供深度护肤报告的列表、详情、已读标记、肌肤成长曲线（`/growth-chart`）以及一键重新生成（`/regenerate`）接口。同时内置对旧版不完整历史报告的 `skin_processor` 降级补全能力，以及通过 `media.Stable` 重写报告中携带的临时图片链接。

```mermaid
flowchart TB
    MiniApp["微信小程序<br/>/api/mojing/deep-reports/*"] --> RepH["deepreport.Handler"]
    RepH -->|"list / detail / read / growth"| ResearchCli["upstream.Client (deep_research)"]
    RepH -->|"历史不完整报告降级补全"| ProcCli["upstream.Client (skin_processor)"]
    RepH -->|"重写过期签名图"| StableMedia["media.Stable"]
    RepH -->|"POST /:id/regenerate<br/>(10m resty SSE)"| AgentCli["mojing_agent"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant MiniApp as 微信小程序
    participant RepH as deepreport.Handler
    participant ResearchSvc as deep_research
    participant ProcSvc as skin_processor
    participant AgentPy as mojing_agent

    Note over MiniApp,AgentPy: 场景一：读取深度报告详情与历史降级
    MiniApp->>RepH: GET /deep-reports/:report_id
    RepH->>ResearchSvc: 查询深度报告正文与章节
    alt 报告存在但部分历史结构字段缺失
        RepH->>ProcSvc: 可选回退读取 skin_processor 补充页面数据
    end
    RepH->>RepH: project.go 归一化结构 + media.Stable 重写图片链接
    RepH-->>MiniApp: AppJSON 返回完整报告

    Note over MiniApp,AgentPy: 场景二：重新生成报告
    MiniApp->>RepH: POST /deep-reports/:report_id/regenerate
    RepH->>AgentPy: 发起异步重生成对话指令 (10m 超时 / 1MiB 响应保护)
    RepH-->>MiniApp: AppJSON 返回新任务追踪信息
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/deepreport/handler.go) | `Handler`, `New`, `Register`, `list`, `detail`, `markRead`, `growth`, `regenerate` | 挂载 5 个深度报告接口并装配 `research`/`processor`/`stable`/`agent` |
| [project.go](file:///home/yang/mojing/mojing-backend/internal/deepreport/project.go) | 报告正文投影与字段归一化辅助函数 | 统一解析多章节分析结构与成长曲线数据 |
| [unavailable.go](file:///home/yang/mojing/mojing-backend/internal/deepreport/unavailable.go) | 报告不可用/缺失态安全降级构造 | 当上游部分数据缺失时构造前端可渲染的友好降级提示 |

---

## 4. 结构体 / 类与字段参数详解

### `Handler`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/deepreport/handler.go#L27-L33)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `research` | `*upstream.Client` | 对接 `deep_research` 深度报告主服务 |
| `processor` | `*upstream.Client` | 对接 `skin_processor`，用于历史不完整报告兜底补全 |
| `stable` | `*media.Stable` | 重写报告内临时预签名图 |
| `agent` | `*resty.Client` | 调用 `mojing_agent` 触发报告重生成（`10m` 超时、`1 MiB` 响应上限） |

---

## 5. 核心函数与方法逐一剖析

1. **`New` 中的 `agent` 客户端配置** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/deepreport/handler.go#L35-L43))
   - 设置 `Accept: text/event-stream`、`Timeout: 10*time.Minute` 与 `SetResponseBodyLimit(1 << 20)`，安全发起报告重生成调用。
2. **`listQuery` 分页约束** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/deepreport/handler.go#L53-L56))
   - 默认 `limit=20`，强制 `min=1, max=100`、`offset >= 0`，防止一次性拉取全量长报告导致数据库与网络拥塞。

---

## 6. 设计原则与架构思路

- **渐进式历史数据兼容**：通过 `processor` 可选回退和 `unavailable.go` 降级构造，确保早期版本生成的旧报告在界面改版后依然不会白屏报错。

---

## 7. 生产防坑指南

1. **分页上限硬约束**：深度报告单条体积较大，列表接口务必保留 `max=100` 校验并只投影摘要字段，正文按需在 `detail` 接口拉取。

---

## 8. 高频面试八股关联

- **优雅降级（Graceful Degradation）**：当非核心辅助数据或历史版本字段缺失时，返回部分可用视图与友好占位提示，而非整页 500 崩溃。
