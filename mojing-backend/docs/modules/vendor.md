# `internal/vendor` 模块文档（厂商产线测试、固件发布与定点 OTA 运维）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/vendor/handler.go)

---

## 1. 模块职责与架构图

`internal/vendor` 为硬件制造厂商、产线烧录与运维人员提供 `/vendor/mojing/*` 管理接口，涵盖固件版本列表、64 MiB 固件包上传发布、产线出厂注册引导密钥获取（含强审计与防缓存头）以及单台设备定点 OTA 状态查询与推送。

```mermaid
flowchart LR
    VendorOps["厂商产线/运维脚本<br/>Authorization: Bearer <vendor_token>"] --> AuthZ["h.authorize()<br/>查 backend.vendor_test_tokens<br/>(仅比对 HashSecret)"]
    AuthZ -->|"通过"| VendorH["vendor.Handler"]
    VendorH -->|"GET/POST firmware/releases"| FwMod["firmware.PublishArtifact<br/>(上限 64 MiB LimitReader)"]
    VendorH -->|"GET factory/bootstrap"| BootSecret["下发产线引导密钥<br/>Cache-Control: no-store"]
    VendorH -->|"写操作/读密钥必审计"| AuditDB["PostgreSQL<br/>admin_operation_audits"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Vendor as 厂商运维脚本
    participant VendorH as vendor.Handler
    participant PgDB as PostgreSQL
    participant FwMod as firmware.Handler

    Vendor->>VendorH: POST /vendor/mojing/firmware/releases (Bearer vendor_token)
    VendorH->>PgDB: 校验 HashSecret(token) 在 vendor_test_tokens 且未过期
    VendorH->>VendorH: io.LimitReader(..., 64MiB + 1) 读取并精确拦截超限包
    VendorH->>FwMod: PublishArtifact(固件包字节 + 版本元数据)
    FwMod-->>VendorH: 返回 release_id
    VendorH->>PgDB: 写入 admin_operation_audits 运维审计记录
    VendorH-->>Vendor: 返回发布成功 JSON
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `maxFirmwareUploadBytes` | 常量 (`64 << 20`) | [handler.go](file:///home/yang/mojing/mojing-backend/internal/vendor/handler.go#L33) | 单次固件上传硬上限 64 MiB |
| `Handler` | 结构体 | [handler.go](file:///home/yang/mojing/mojing-backend/internal/vendor/handler.go#L36-L43) | 聚合 `db`、`fw`（`*firmware.Handler`）与 `cfg` |
| `New` / `Register` | 构造与挂载 | [handler.go](file:///home/yang/mojing/mojing-backend/internal/vendor/handler.go#L46-L55+) | 挂载 `/vendor/mojing/*` 厂商专用路由 |

---

## 4. 结构体 / 类与字段参数详解

### `Handler`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/vendor/handler.go#L36-L43)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `db` | `*pgxpool.Pool` | 校验厂商 Token、查询设备状态、写入 `admin_operation_audits` 审计日志 |
| `fw` | `*firmware.Handler` | 复用 `PublishArtifact` 上传 TOS 落库与 `StartOTARelease` 定点推 OTA |
| `cfg` | `config.Config` | 读取 `DeviceRegistration` 产线注册开关、批次号与引导密钥 |

---

## 5. 核心函数与方法逐一剖析

1. **厂商 Token 独立鉴权（`authorize`）**
   - 与小程序用户表完全隔离，读取 `backend.vendor_test_tokens` 并只比对 `auth.HashSecret(bearer)` 摘要，数据库不留存明文厂商密钥。
2. **精确超限探测（`maxFirmwareUploadBytes + 1`）**
   - 读取上传固件时使用 `io.LimitReader(src, 64<<20 + 1)`：读到刚好 `64 MiB + 1` 字节即可立刻判定超限返回错误，无需把超大文件全部读完，既精确又防 OOM。
3. **强制合规审计（`admin_operation_audits`）**
   - 包括读取 `factory/bootstrap` 敏感产线密钥以及所有固件发布/定点 OTA 操作，均强制写审计表并附带 `Cache-Control: no-store` 响应头，防止代理服务器缓存产线引导密钥。

---

## 6. 设计原则与架构思路

- **运维权限与用户权限物理隔离**：厂商 Token 独立鉴权、独立路由前缀、独立审计表，即使某个普通用户账号泄露也绝无可能触及产线固件发布接口。

---

## 7. 生产防坑指南

1. **产线引导密钥禁止被 CDN/Nginx 缓存**：`factory/bootstrap` 响应必须带 `Cache-Control: no-store`，避免中间层网关缓存后把密钥泄漏给后续非授权请求。
2. **`LimitReader(N+1)` 边界技巧**：只用 `LimitReader(N)` 无法区分“刚好等于 N 的合法固件”与“被截断的超限固件”，多读 1 字节（`N+1`）是标准 Go 工程解法。

---

## 8. 高频面试八股关联

- **HTTP 防缓存敏感响应头**：`Cache-Control: no-store`（完全禁止任何中间缓存或浏览器磁盘落盘，比 `no-cache` 更严格）。
- **操作审计（Audit Trail）设计要素**：谁（Operator/TokenID）、何时、从何 IP/TraceID、对哪个资源执行了什么动作及变更前后摘要。
