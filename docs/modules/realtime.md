# `internal/realtime` 模块文档（Centrifugo JWT 签发与 WebSocket 反向代理）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/realtime/handler.go)、[proxy.go](file:///home/yang/mojing/mojing-backend/internal/realtime/proxy.go)

---

## 1. 模块职责与架构图

`internal/realtime` 处于微信小程序实时通信通道的接入边界：一方面通过 `POST /api/mojing/realtime/token` 为已鉴权用户签发带私有频道白名单和 15 分钟有效期的 Centrifugo HMAC-SHA256 JWT；另一方面通过 `proxy.go` 把 `/connection/websocket` 反向代理至后端 Centrifugo 网关。

```mermaid
flowchart LR
    MiniApp["微信小程序"] -->|"1. POST /realtime/token<br/>(Bearer JWT)"| TokenH["realtime.Handler"]
    TokenH -->|"校验频道白名单 + HS256"| JwtOut["签发 15 分钟 Centrifugo JWT<br/>(sub + channels 白名单)"]
    MiniApp -->|"2. WS /connection/websocket"| WsProxy["realtime/proxy.go<br/>WebSocket 反向代理"]
    WsProxy -->|"Upgrade 转发"| CentGW["Centrifugo 网关"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant MiniApp as 微信小程序
    participant TokenH as realtime.Handler
    participant WsProxy as realtime/proxy.go
    participant CentGW as Centrifugo网关

    MiniApp->>TokenH: POST /api/mojing/realtime/token (可选指定 channels)
    TokenH->>TokenH: auth.Current(c) 获取当前 UserID
    TokenH->>TokenH: 校验 h.secret 非空 + 严格检查 channels 仅限当前用户私有频道
    TokenH-->>MiniApp: 返回 HS256 JWT (有效期 15 分钟)
    MiniApp->>WsProxy: WebSocket 握手 /connection/websocket
    WsProxy->>CentGW: 反向代理 WebSocket 连接与帧透传
    CentGW->>CentGW: 使用共享 TokenHMACSecretKey 验签 JWT 并自动订阅 channels
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/realtime/handler.go) | `Handler`, `New`, `Register`, `token` | 校验频道归属白名单并签发 15 分钟 HS256 Centrifugo 连接 JWT |
| [proxy.go](file:///home/yang/mojing/mojing-backend/internal/realtime/proxy.go) | WebSocket 反向代理注册与转发器 | 将客户端 `/connection/websocket` 透传至内部 Centrifugo 端口 |

---

## 4. 结构体 / 类与字段参数详解

### `Handler` & `tokenBody`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/realtime/handler.go#L23-L41)）

| 符号 / 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `secret` | `string` | 与 Centrifugo 共享的 `TokenHMACSecretKey`，为空时 Fail-Fast 拒绝签发 |
| `tokenBody.Channels` | `[]string` | 客户端请求订阅的频道列表；空请求体时默认授予当前用户全部 4 个标准私有频道 |

---

## 5. 核心函数与方法逐一剖析

1. **`token(c *gin.Context)`** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/realtime/handler.go#L49-L60+))
   - **空密钥拦截**：若 `h.secret == ""` 立即返回 `REALTIME_TOKEN_SECRET_UNRESOLVED`，绝不签发空密钥弱签名 Token。
   - **越权订阅防护**：即使用户传了自定义 `channels`，也会逐条核对是否属于 `user:<当前UserID>:*` 白名单，杜绝横向越权偷听他人消息/任务流。
   - **可选空体兼容**：`c.Request.ContentLength > 0` 才做 JSON 绑定，兼容小程序直接发空 POST 获取全量默认频道的调用方式。

---

## 6. 设计原则与架构思路

- **集中认证 -> 边缘无状态鉴权**：小程序只需持有业务 `Bearer` 令牌换取短时效（15 分钟）的 Centrifugo JWT，Centrifugo 网关本身无需访问业务数据库即可完成海量 WebSocket 连接验签与自动订阅。

---

## 7. 生产防坑指南

1. **WebSocket 代理必须豁免全局 10s HTTP 超时**：`httpx.Timeout` 中间件会自动识别并跳过 WebSocket 升级请求，否则长连接会在 10 秒整被强制断线。
2. **JWT 有效期与断线重连刷新**：Token 有效期为 15 分钟，仅用于建立 WS 握手及初始订阅；客户端断线重连前应重新调用 `/realtime/token` 获取新令牌。

---

## 8. 高频面试八股关联

- **WebSocket 协议升级（HTTP 101 Switching Protocols）**：客户端携带 `Upgrade: websocket`、`Connection: Upgrade` 与 `Sec-WebSocket-Key`，反向代理必须保留 hop-by-hop 升级头并建立双向 TCP 隧道。
