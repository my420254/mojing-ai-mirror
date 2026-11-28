# `internal/rtc` 模块文档（火山引擎 RTC 房间会话管理与 Token 签发）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/rtc/handler.go)、[token.go](file:///home/yang/mojing/mojing-backend/internal/rtc/token.go)

---

## 1. 模块职责与架构图

`internal/rtc` 负责为发起实时语音通话的魔镜硬件端创建或复用火山引擎 RTC 房间会话，并按火山官方 `001` 版本算法签发加密二进制 AccessToken。

```mermaid
flowchart LR
    Mirror["物理/虚拟魔镜"] -->|"POST /internal/devices/:id/rtc/credential"| DevInternal["device/register_internal"]
    DevInternal -->|"InternalDeps.RTCCredential"| RtcH["rtc.Handler.GetCredential"]
    RtcH -->|"1. AuthenticateDevice"| DevAuth["device.Handler"]
    RtcH -->|"2. 查绑定用户（防匿名白嫖）"| PgDB["PostgreSQL<br/>user_device_bindings / device_rtc_rooms"]
    RtcH -->|"3. 签发 001 AccessToken"| TokenGen["token.go<br/>HMAC-SHA256 签名"]
    RtcH -->|"4. 存 rtc_token_hash"| PgDB
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Mirror as 物理/虚拟魔镜
    participant DevReg as device/register_internal
    participant RtcH as rtc.Handler
    participant PgDB as PostgreSQL
    participant TokenGen as rtc/token.go

    Mirror->>DevReg: POST /internal/devices/:id/rtc/credential
    DevReg->>RtcH: GetCredential(ctx, req, meta)
    RtcH->>DevReg: AuthenticateDevice 校验设备签名/令牌
    RtcH->>RtcH: 读取环境变量 MOJING_VOLC_RTC_APP_ID / APP_KEY
    RtcH->>PgDB: 查询设备活跃绑定用户（未绑定返回 DEVICE_NOT_BOUND）
    RtcH->>PgDB: prepareCredentialSession 复用 active 房间或新建房间
    RtcH->>TokenGen: 按 001 二进制协议签发实时音视频 AccessToken
    RtcH->>PgDB: 刷新 rtc_token_hash 与 trace_id（不落盘明文 Token）
    RtcH-->>Mirror: 返回 room_id, rtc_user_id, bot_user_id, task_id, token
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/rtc/handler.go) | `Handler`, `New`, `GetCredential` | 鉴权校验、防未绑定设备白嫖、房间会话复用/新建与 Token 哈希落库 |
| [token.go](file:///home/yang/mojing/mojing-backend/internal/rtc/token.go) | 火山 RTC `001` 版本 AccessToken 二进制打包与 HMAC 签名实现 | 生成支持实时音频/推流权限的临时凭证 |

---

## 4. 结构体 / 类与字段参数详解

### `Handler`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/rtc/handler.go#L28-L33)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `pool` | `*pgxpool.Pool` | 读写 `backend.device_rtc_rooms` 与 `backend.user_device_bindings` |
| `devices` | `*device.Handler` | 调用 `AuthenticateDevice` 完成设备身份认证 |

---

## 5. 核心函数与方法逐一剖析

1. **`GetCredential`** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/rtc/handler.go#L49-L55+))
   - **动态读取密钥**：每次签发从环境变量读取 `MOJING_VOLC_RTC_APP_ID` 与 `MOJING_VOLC_RTC_APP_KEY`，支持运维热刷新密钥而无需重启或重建 Handler。
   - **归属防线**：严格要求设备处于活跃绑定态（否则返回 `DEVICE_NOT_BOUND`），避免未绑定设备消耗昂贵的云端实时语音对话算力。
   - **确定性标识 + 房间复用**：基于设备哈希推导 `room_id`、`rtc_user_id`、`bot_user_id`，优先复用已有 `room_status='active'` 记录，降低并发重连产生的孤儿房间数。

---

## 6. 设计原则与架构思路

- **最小暴露（Token 仅存哈希）**：数据库 `device_rtc_rooms` 仅保存 `rtc_token_hash` 用于审计与关联，不存明文 Token。
- **房间会话复用**：设备端短时间断线重连时复用同一个 `active` 房间，配合 `internal/volcrtc` 回调精确追踪房间终态。

---

## 7. 生产防坑指南

1. **匿名设备防刷**：绝对不能跳过 `user_device_bindings` 活跃绑定检查直接发 RTC Token，否则任何拿到固件密钥的出厂测试机都能无限拉起火山语音助手房间。
2. **房间退房协同**：结束对话时由 `mojing_agent` / `device` 下发 `leaveRoom` MQTT 指令通知设备退房，并与火山回调协同关闭数据库 `active` 状态。

---

## 8. 高频面试八股关联

- **音视频 RTC Token 签发机制**：服务端基于 AppKey 对 `AppID + RoomID + UserID + 权限位掩码 + 过期时间戳` 做 HMAC-SHA256 签名，使客户端无需联网查鉴权中心即可毫秒级加入房间。
