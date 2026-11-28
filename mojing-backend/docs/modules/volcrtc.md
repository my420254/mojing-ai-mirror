# `internal/volcrtc` 模块文档（火山引擎 RTC 服务端事件回调验签与幂等落库）

> 对应源码：[callback.go](file:///home/yang/mojing/mojing-backend/internal/volcrtc/callback.go)

---

## 1. 模块职责与架构图

`internal/volcrtc` 接收火山引擎 RTC 服务端推送的房间生命周期事件、ASR/TTS 字幕与 Function Call 回调，经过 2 MiB 请求体限制、恒定时间签名校验、房间归属核对后，以 `(room_id, event_kind, payload_sha256)` 唯一索引幂等持久化到 `backend.device_rtc_callback_events`。

```mermaid
flowchart LR
    VolcCloud["火山引擎 RTC 云端"] -->|"POST /volc/callback/:room_id<br/>POST /volc/callback/:room_id/fc"| Limit2MB["io.LimitReader (2 MiB)"]
    Limit2MB --> SigCheck["subtle.ConstantTimeCompare<br/>校验回调签名"]
    SigCheck -->|"签名非法"| Err401["拒绝请求"]
    SigCheck -->|"验签通过"| RoomCheck["校验 device_rtc_rooms<br/>防串房伪造"]
    RoomCheck --> IdemUpsert["ON CONFLICT (room_id, event_kind, payload_sha256)<br/>DO UPDATE 幂等落库"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant VolcCloud as 火山RTC服务端
    participant VolcH as volcrtc.Handler
    participant PgDB as PostgreSQL

    VolcCloud->>VolcH: POST /volc/callback/:room_id (或 /fc)
    VolcH->>VolcH: io.LimitReader 读取请求体（上限 2 MiB）
    VolcH->>VolcH: 解析签名字段并使用 subtle.ConstantTimeCompare 比对 CallbackSignature
    VolcH->>PgDB: 查询 device_rtc_rooms 确认 room_id 与 task_id 合法归属
    VolcH->>VolcH: 计算 payload_sha256 指纹
    VolcH->>PgDB: INSERT INTO device_rtc_callback_events ... ON CONFLICT DO UPDATE
    PgDB-->>VolcH: 落库成功
    VolcH-->>VolcCloud: 返回 HTTP 200 确认接收（避免火山云端重复退避重试）
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `Handler` | 结构体 | [callback.go](file:///home/yang/mojing/mojing-backend/internal/volcrtc/callback.go#L35-L40) | 持有 `db`（`*pgxpool.Pool`）与 `cfg`（读取 `VolcRTC.CallbackSignature`） |
| `New` / `Register` | 构造与挂载 | [callback.go](file:///home/yang/mojing/mojing-backend/internal/volcrtc/callback.go#L43-L55+) | 注册 `/status`、房间事件回调及 Function Call 回调路由 |
| `roomCallback` / `functionCallCallback` | 回调处理器 | [callback.go](file:///home/yang/mojing/mojing-backend/internal/volcrtc/callback.go#L54-L55+) | 验签、归属核验与内容哈希幂等写入 |

---

## 4. 结构体 / 类与字段参数详解

### `Handler`（[callback.go](file:///home/yang/mojing/mojing-backend/internal/volcrtc/callback.go#L35-L40)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `db` | `*pgxpool.Pool` | 查询 `device_rtc_rooms` 并幂等写入 `device_rtc_callback_events` |
| `cfg` | `config.Config` | 提供 `VolcRTC.CallbackSignature` 预期签名密钥 |

---

## 5. 核心函数与方法逐一剖析

1. **恒定时间验签（`subtle.ConstantTimeCompare`）**
   - 防止攻击者利用普通字符串 `==` 早退特性测量响应时间差异来逐字节爆破回调签名（时序侧信道攻击）。
2. **基于载荷 SHA-256 的自然幂等键**
   - 第三方 Webhook 往往不一定保证全局唯一 `event_id` 语义一致，使用 `(room_id, event_kind, payload_sha256)` 复合唯一索引执行 `ON CONFLICT DO UPDATE`，确保云端超时重发同一事件不会产生重复事件行。

---

## 6. 设计原则与架构思路

- **公开回调零信任防御**：虽然回调路径挂载在根路由供第三方云服务公网投递，但同时具备“体量上限 + 恒定时间签名 + 房间表归属验证 + 内容哈希幂等”四道防线。

---

## 7. 生产防坑指南

1. **Webhook 必须快响应**：第三方回调通常只有几秒超时阈值，处理逻辑应保持轻量化落库并立刻回 200，避免耗时业务阻塞引发云端重放风暴。
2. **切勿直接用 `==` 比对密钥或签名**：任何面向公网的静态密钥/HMAC 校验都必须使用 `crypto/subtle.ConstantTimeCompare`。

---

## 8. 高频面试八股关联

- **时序侧信道攻击（Timing Attack）与恒定时间比较**：`==` 在首个不匹配字节即返回导致耗时随匹配前缀长度递增；`ConstantTimeCompare` 始终遍历完整切片长度后再返回结果。
- **Webhook 幂等去重设计**：优先使用平台提供的 `delivery_id`/`event_id`，缺失时结合业务主键与载荷 SHA-256 构造唯一约束。
