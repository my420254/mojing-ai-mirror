# `internal/auth` 模块文档（多方式认证、不透明令牌、OTP 防刷与账号体系）

> 对应源码：[handlers.go](file:///home/yang/mojing/mojing-backend/internal/auth/handlers.go)、[handlers_login.go](file:///home/yang/mojing/mojing-backend/internal/auth/handlers_login.go)、[identity.go](file:///home/yang/mojing/mojing-backend/internal/auth/identity.go)、[mobile_rebind.go](file:///home/yang/mojing/mojing-backend/internal/auth/mobile_rebind.go)、[user.go](file:///home/yang/mojing/mojing-backend/internal/auth/user.go)、[verification.go](file:///home/yang/mojing/mojing-backend/internal/auth/verification.go)、[wechat.go](file:///home/yang/mojing/mojing-backend/internal/auth/wechat.go)

---

## 1. 模块职责与架构图

`internal/auth` 是 `mojing-backend` 的统一身份认证与账户中心，承载用户名密码注册/登录、微信小程序 `code2Session` 登录、手机/邮箱验证码登录、Refresh Token 轮换、登出吊销、个人资料/头像更新以及手机号安全换绑。鉴权采用 **“不透明随机令牌（Opaque Bearer Token）+ DB 存储 SHA-256 哈希”** 方案，配合 Redis `cache.Store` 加速校验与 `ratelimit.Limiter` 防止验证码暴力试错。

```mermaid
flowchart TB
    PublicReq["公开认证入口<br/>RegisterPublic (限流保护)"] --> AuthHandlers["Authenticator<br/>密码 / 微信 / OTP / Refresh"]
    AuthHandlers -->|"密码加盐哈希"| Bcrypt["bcrypt.DefaultCost"]
    AuthHandlers -->|"微信 code 换 openid"| WxAPI["微信 code2Session API"]
    AuthHandlers -->|"OTP 发送/试错限流"| RateLimit["ratelimit.Limiter"]
    AuthHandlers -->|"签发 Opaque Token"| TokenDB["PostgreSQL<br/>auth_tokens (SHA-256 哈希)"]
    ProtectedReq["受保护接口<br/>RegisterProtected"] --> RequireMW["Require 中间件<br/>解析 Bearer Token"]
    RequireMW -->|"Cache-Aside 查令牌"| RedisCache["cache.Store"]
    RedisCache -->|"未命中回源"| TokenDB
    RequireMW -->|"注入 auth.Current(c)"| UserCtx["auth.User{TokenID, UserID, Platform}"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Client as 微信小程序/App
    participant AuthMW as auth.Require中间件
    participant AuthSvc as Authenticator
    participant Cache as cache.Store(Redis)
    participant PgDB as PostgreSQL

    Note over Client,PgDB: 阶段一：登录签发与 Refresh 令牌轮换
    Client->>AuthSvc: POST /auth/password-login 或 /auth/wechat-miniprogram-login
    AuthSvc->>PgDB: 校验凭据并在事务内写入新 auth_tokens (存 token SHA-256 哈希)
    AuthSvc-->>Client: 返回明文 access_token + refresh_token

    Note over Client,PgDB: 阶段二：受保护接口鉴权（Cache-Aside 加速）
    Client->>AuthMW: 携带 Authorization: Bearer <token>
    AuthMW->>AuthMW: 计算 tokenHash = sha256(token)
    AuthMW->>Cache: GetOrLoadJSON("auth:token:" + tokenHash)
    alt 缓存未命中
        Cache->>PgDB: 查询 auth_tokens 且未过期/未吊销
        PgDB-->>Cache: 返回 User{TokenID, UserID, Platform}
    end
    AuthMW->>AuthMW: 写入 gin.Context (auth.Current(c))

    Note over Client,PgDB: 阶段三：登出或轮换吊销
    Client->>AuthSvc: POST /auth/logout 或 /auth/refresh
    AuthSvc->>PgDB: 标记旧令牌 revoked_at = now()
    AuthSvc->>Cache: Delete(tokenCacheKey) 立即失效 Redis 缓存
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [user.go](file:///home/yang/mojing/mojing-backend/internal/auth/user.go) | `User`, `Current`, `AvatarUploader`, `Authenticator`, `WithInfra` | 定义用户身份上下文、`AvatarUploader` 防腐接口、缓存键生成与 `Require` 鉴权链 |
| [handlers.go](file:///home/yang/mojing/mojing-backend/internal/auth/handlers.go) | `RegisterPublic`, `RegisterProtected`, `passwordRegister`, `passwordLogin`, `refresh`, `logout`, `me`, `updateProfile` | 公开/受保护路由挂载、密码登录注册、令牌轮换与用户资料更新 |
| [handlers_login.go](file:///home/yang/mojing/mojing-backend/internal/auth/handlers_login.go) | `phoneCodeLogin`, `emailCodeLogin`, `wechatMiniProgramLogin` | 手机/邮箱 OTP 登录及微信小程序登录与自动建号 |
| [identity.go](file:///home/yang/mojing/mojing-backend/internal/auth/identity.go) | 账号身份解析与多端认证主体绑定事务辅助函数 | 处理 `users` 与 `auth_identities` 的关联与并发建号冲突 |
| [verification.go](file:///home/yang/mojing/mojing-backend/internal/auth/verification.go) | `sendVerificationCode`, OTP 校验与防暴力破解计数 | 生成/核销一次性验证码，结合 `ratelimit.IncrWithTTL` 限制试错次数 |
| [mobile_rebind.go](file:///home/yang/mojing/mojing-backend/internal/auth/mobile_rebind.go) | `rebindMobile` | 校验短信验证码后原子换绑手机号并更新身份凭据 |
| [wechat.go](file:///home/yang/mojing/mojing-backend/internal/auth/wechat.go) | 微信 `code2Session` HTTP 调用 | 拿前端 `code` 向微信服务器换取 `openid` / `unionid` |

---

## 4. 结构体 / 类与字段参数详解

### `User` & `Authenticator`（[user.go](file:///home/yang/mojing/mojing-backend/internal/auth/user.go#L30-L60)）

| 结构体 | 字段 | 类型 | 说明 |
| :--- | :--- | :--- | :--- |
| `User` | `TokenID` | `string` | 对应 `backend.auth_tokens.id`，用于登出精准吊销当前会话 |
| `User` | `UserID` | `string` | 对应 `backend.users.id`，下游所有业务表的归属外键 |
| `User` | `Platform` | `string` | 平台来源（`miniprogram`/`ios`/`android`/`web`） |
| `Authenticator` | `pool` | `*pgxpool.Pool` | 持久化读写认证凭据、令牌和验证码事件 |
| `Authenticator` | `avatar` | `AvatarUploader` | 解耦 `media` 模块的头像上传接口 |
| `Authenticator` | `cache` / `limiter` | `*cache.Store` / `*ratelimit.Limiter` | 可选 Redis 加速与防刷组件（`nil` 时优雅退化直查 DB） |

---

## 5. 核心函数与方法逐一剖析

1. **`RegisterPublic` & `RegisterProtected`** ([handlers.go](file:///home/yang/mojing/mojing-backend/internal/auth/handlers.go#L24-L44))
   - 严格区分公开路由与需 `Require` 中间件校验的路由；`/auth/me` 与 `/user/profile` 共享同一查询处理器兼容双端路径。
2. **`Require` + `Current(c)`** ([user.go](file:///home/yang/mojing/mojing-backend/internal/auth/user.go#L42-L44))
   - 从 `Authorization: Bearer <token>` 计算 SHA-256 哈希，优先经 `cache.GetOrLoadJSON` 命中，未命中回源 DB 校验未吊销且未过期后注入 `c.Set(userKey, user)`；下游业务通过 `auth.Current(c)` 强类型取出当前用户。
3. **`refresh`（Refresh Token 轮换）**
   - 校验旧 `refresh_token` 哈希后在事务内立即吊销旧令牌对并签发全新令牌对，同时清理旧访问令牌 Redis 缓存，防止 Refresh Token 泄露后被无限复用。
4. **`profileBody` 指针局部更新** ([handlers.go](file:///home/yang/mojing/mojing-backend/internal/auth/handlers.go#L70-L75))
   - 使用 `*string` 区分“前端未传字段（`nil` -> SQL `coalesce` 保留原值）”与“显式传空串清空”。

---

## 6. 设计原则与架构思路

- **Opaque Token 优于无状态 JWT**：移动与硬件场景下经常需要“踢下线/立即登出/换绑吊销”，不透明令牌配合 DB 哈希 + Redis Cache-Aside 既有接近 JWT 的读取延迟，又保留即时服务端吊销能力。
- **防腐接口解耦（`AvatarUploader`）**：`auth` 不直接导入 `media`，通过单方法接口接入头像上传，消除包循环依赖并方便单测 Mock。

---

## 7. 生产防坑指南

1. **数据库绝不存明文 Token**：`backend.auth_tokens` 仅存令牌的 SHA-256 十六进制摘要，即使数据库备份泄露也无法伪造登录态。
2. **令牌吊销必须同步删缓存**：`logout`、`refresh` 或密码重置使令牌失效时，务必同步调用 `cache.Delete(tokenCacheKey(hash))`，否则已吊销 Token 在缓存 TTL 过期前仍能继续放行。

---

## 8. 高频面试八股关联

- **Opaque Token vs JWT**：JWT 难以即时主动吊销（除非引入黑名单从而退化为有状态）；Opaque Token + Redis Cache-Aside 在高并发性能与即时吊销安全性之间取得最佳平衡。
- **bcrypt 加盐慢哈希**：`bcrypt` 内置随机盐防彩虹表，且可通过 Cost 因子控制计算耗时以抵御 GPU 离线暴力破解。
