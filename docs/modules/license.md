# `internal/license` 模块文档（设备商业授权查询与激活管理）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/license/handler.go)、[device_internal.go](file:///home/yang/mojing/mojing-backend/internal/license/device_internal.go)

---

## 1. 模块职责与架构图

`internal/license` 管理魔镜设备的第三方商业能力授权（默认 `volc_rtc` 火山引擎实时音视频 License）：提供小程序端授权状态查询接口 `GET /devices/:device_id/license`，并向 `internal/device` 提供内部激活与凭证查询回调。

```mermaid
flowchart LR
    MiniApp["微信小程序"] -->|"GET /devices/:id/license"| LicHandler["license.Handler"]
    LicHandler -->|"EnsureBound 越权校验"| DeviceH["device.Handler"]
    Mirror["物理/虚拟魔镜"] -->|"POST /internal/devices/:id/license/activate"| DeviceInternal["device/register_internal.go"]
    DeviceInternal -->|"InternalDeps 回调"| LicInternal["license/device_internal.go<br/>ActivateLicense / LicenseCredential"]
    LicHandler --> PgDB["PostgreSQL<br/>device_licenses 表"]
    LicInternal --> PgDB
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Mirror as 物理/虚拟魔镜
    participant DevReg as device/register_internal
    participant LicMod as license/device_internal
    participant PgDB as PostgreSQL
    participant MiniApp as 微信小程序

    Mirror->>DevReg: POST /internal/devices/:id/license/activate (provider="volc_rtc")
    DevReg->>DevReg: deviceAuth 校验设备身份
    DevReg->>LicMod: 回调 LicenseActivate(deviceID, provider, req)
    LicMod->>PgDB: 事务内写入/更新 backend.device_licenses 状态为 active
    LicMod-->>Mirror: 返回授权激活结果

    MiniApp->>LicMod: GET /devices/:device_id/license?provider=volc_rtc
    LicMod->>DevReg: EnsureBound(userID, deviceID) 校验绑定归属
    LicMod->>PgDB: 查询 device_licenses 状态与错误信息
    LicMod-->>MiniApp: AppJSON 返回授权状态
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/license/handler.go) | `Handler`, `New`, `Register`, `status` | 小程序端越权校验及查询设备 License 激活状态 |
| [device_internal.go](file:///home/yang/mojing/mojing-backend/internal/license/device_internal.go) | `ActivateLicense`, `LicenseCredential` | 为设备五步激活流水线提供授权激活与凭证查询实现 |

---

## 4. 结构体 / 类与字段参数详解

### `Handler` & `statusQuery`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/license/handler.go#L25-L46)）

| 符号 / 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `pool` | `*pgxpool.Pool` | 读写 `backend.device_licenses` 与 `backend.devices` |
| `devices` | `*device.Handler` | 校验用户与设备绑定关系（`EnsureBound`） |
| `statusQuery.Provider` | `string` | 授权提供商标识，默认为 `"volc_rtc"` |

---

## 5. 核心函数与方法逐一剖析

1. **`status(c *gin.Context)`** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/license/handler.go#L49-L60+))
   - 先执行 `h.devices.EnsureBound(ctx, user.UserID, deviceID)` 防止越权窥探他人设备授权状态，再按 `provider`（默认 `volc_rtc`）查询授权表。
2. **`ActivateLicense` / `LicenseCredential`** ([device_internal.go](file:///home/yang/mojing/mojing-backend/internal/license/device_internal.go))
   - 作为 `device.InternalDeps` 注入到 `/internal/devices/:device_id/license/*` 路由中，使虚拟魔镜或物理魔镜在配网激活阶段幂等完成 License 激活。

---

## 6. 设计原则与架构思路

- **依赖倒置破除循环引用**：`license` 导入 `device` 以复用 `EnsureBound`，因此由 `cmd/mojing-server` 把 `license` 方法作为回调函数注入 `device.InternalDeps`，避免 `device` 反向导入 `license`。

---

## 7. 生产防坑指南

1. **授权激活幂等性**：设备配网重连或重试激活流程时可能多次调用 `/license/activate`，数据库写入必须幂等，不能因为重复激活扣减多余商业配额或报唯一键冲突错误。

---

## 8. 高频面试八股关联

- **Go 包依赖架构（DAG 有向无环图）**：通过高阶函数回调或接口注入打破两个业务域之间的双向依赖。
