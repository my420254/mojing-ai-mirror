# `internal/skindiary` 模块文档（肌肤日记跨版本兼容读取与媒体持久化重写）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/skindiary/handler.go)、[local.go](file:///home/yang/mojing/mojing-backend/internal/skindiary/local.go)、[content.go](file:///home/yang/mojing/mojing-backend/internal/skindiary/content.go)

---

## 1. 模块职责与架构图

`internal/skindiary` 为微信小程序提供肌肤日记的只读查询接口（`/api/mojing/skin-diaries/*`）：启用本地库连接池（`h.pool != nil`）时优先由 [local.go](file:///home/yang/mojing/mojing-backend/internal/skindiary/local.go) 直查 PostgreSQL（失败直接返回错误，不隐式回退下游）；仅在 `h.pool == nil`（契约/独立网关模式）时通过 `upstream.Client.GetFirst` 请求新版 `/render-views` 与旧版 `/service-contents`，并借助 `media.Stable` 将临时 TOS 预签名链接原地重写为稳定访问 URL。

```mermaid
flowchart LR
    MiniApp["微信小程序<br/>/api/mojing/skin-diaries/*"] --> DiaryH["skindiary.Handler"]
    DiaryH -->|"GetFirst 兼容双路径"| UpCli["upstream.Client (skin_diary)"]
    UpCli -->|"优先 /render-views<br/>404 回退 /service-contents"| PyDiary["下游 skin_diary 服务"]
    PyDiary -->|"日记内容 + 临时图 URL"| ContentNorm["content.go 解析归一化"]
    ContentNorm -->|"media.Stable.Rewrite"| StableMedia["反查 media_assets<br/>替换为永久稳定链接"]
    StableMedia -->|"AppJSON"| MiniApp
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant MiniApp as 微信小程序
    participant DiaryH as skindiary.Handler
    participant UpCli as upstream.Client
    participant Stable as media.Stable

    MiniApp->>DiaryH: GET /skin-diaries/latest 或 /history 或 /by-request 或 /:diary_id
    DiaryH->>UpCli: GetFirst(["/render-views...", "/service-contents..."])
    UpCli-->>DiaryH: 返回日记原始 JSON
    DiaryH->>DiaryH: content.go 提取并格式化日记结构
    DiaryH->>Stable: Rewrite(...) 扫描并替换临时预签名 TOS 图片链接
    Stable-->>DiaryH: 返回含稳定媒体链接的日记内容
    DiaryH-->>MiniApp: AppJSON 返回结果
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/skindiary/handler.go) | `Handler`, `New`, `WithStore`, `Register`, `byRequest`, `latest`, `history`, `detail` | 挂载四条只读查询路由，负责 `h.pool != nil` 本地库分支与 `pool == nil` 上游双路径调度 |
| [local.go](file:///home/yang/mojing/mojing-backend/internal/skindiary/local.go) | `localByRequest`, `localDetail`, `localList` | PostgreSQL 优先查询与日记源图片 URL 稳定化重写 |
| [content.go](file:///home/yang/mojing/mojing-backend/internal/skindiary/content.go) | 日记内容解析与稳定媒体 URL 重写 | 统一新旧版本返回格式并防止历史日记配图过期 |

---

## 4. 结构体 / 类与字段参数详解

### `Handler` & 路由（[handler.go](file:///home/yang/mojing/mojing-backend/internal/skindiary/handler.go#L31-L54)）

| 字段 / 路由 | 说明 |
| :--- | :--- |
| `diary` | `*upstream.Client`，连接下游 `skin_diary` 服务 |
| `stable` | `*media.Stable`，反查 `backend.media_assets` 把易失预签名 URL 重写为永久资产路由 |
| `/skin-diaries/by-request` | 按 `task_id`、`session_id`、`message_id` 查询 |
| `/skin-diaries/latest` / `/history` / `/:diary_id` | 最新日记、历史分页列表、单篇详情 |

---

## 5. 核心函数与方法逐一剖析

1. **`GetFirst` 双路径兼容**
   - 对接下游服务从旧 `/service-contents` 向新版 `/render-views` 迁移，先试新版，404 自动回退旧版，无需两边同时发版。
2. **`media.Stable.Rewrite` 链接保鲜**
   - 历史肌肤日记保存数周甚至数月后，当年写入的 TOS 临时预签名 URL 早已过期；在读取返回给小程序前动态替换为 `/media/assets/:id` 稳定路径，保证历史日记图片永远可加载。

---

## 6. 设计原则与架构思路

- **向后兼容渐进演进**：利用 `GetFirst` 支持上游多版本接口并存。
- **读时媒体稳定化**：避免在持久化存储中锁死短生命周期的签名 URL。

---

## 7. 生产防坑指南

1. **历史配图裂图**：任何包含用户上传照片或测肤抓拍照的异步产出内容（日记、报告），在返回给前端前都必须经过 `media.Stable` 重写，否则几天后用户回看历史记录时图片全部 403。

---

## 8. 高频面试八股关联

- **微服务接口版本平滑迁移**：通过服务端多路径探测降级（Fallback）或版本协商头避免上下游强耦合同步上线。
