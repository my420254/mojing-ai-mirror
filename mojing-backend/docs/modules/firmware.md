# `internal/firmware` 模块文档（OTA 固件版本管理、TOS 直传与硬件下载跳转）

> 对应源码：[handler.go](file:///home/yang/mojing/mojing-backend/internal/firmware/handler.go)、[tos.go](file:///home/yang/mojing/mojing-backend/internal/firmware/tos.go)、[download.go](file:///home/yang/mojing/mojing-backend/internal/firmware/download.go)、[vendor_release.go](file:///home/yang/mojing/mojing-backend/internal/firmware/vendor_release.go)

---

## 1. 模块职责与架构图

`internal/firmware` 负责智能魔镜的固件版本检查、OTA 升级指令编排、固件包火山 TOS 存储以及硬件端拉取固件的短链下载跳转。

```mermaid
flowchart LR
    MiniApp["微信小程序"] -->|"GET latest / POST ota"| FwH["firmware.Handler"]
    VendorAPI["internal/vendor"] -->|"PublishArtifact / StartOTARelease"| FwH
    FwH -->|"EnsureBound & CreateCommand"| DeviceH["device.Handler"]
    FwH -->|"sync.Once 懒加载 TOS"| TosCli["tos.go<br/>上传包 & 预签名下载"]
    DeviceH -->|"MQTT firmware_update"| Mirror["物理/虚拟魔镜"]
    Mirror -->|"GET /firmware/releases/:id/download"| DownH["download.go"]
    DownH -->|"302 跳转至 TOS 预签名 URL"| VolcTOS["火山引擎 TOS"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Vendor as 厂商运维(vendor)
    participant MiniApp as 微信小程序
    participant FwH as firmware.Handler
    participant DeviceH as device.Handler
    participant Mirror as 物理/虚拟魔镜
    participant VolcTOS as 火山引擎TOS

    Note over Vendor,VolcTOS: 阶段一：厂商发布固件包
    Vendor->>FwH: PublishArtifact(固件二进制 + 版本元数据)
    FwH->>VolcTOS: 上传固件对象并落库 firmware_releases

    Note over Vendor,VolcTOS: 阶段二：触发 OTA 与硬件下载
    MiniApp->>FwH: POST /devices/:device_id/firmware/ota
    FwH->>DeviceH: EnsureBound 校验归属 + CreateCommand("firmware_update")
    DeviceH-->>Mirror: MQTT 下发 firmware_update(含短链 download_url)
    Mirror-->>DeviceH: MQTT 上报 accepted（下载中）
    Mirror->>FwH: GET /api/mojing/firmware/releases/:release_id/download
    FwH->>VolcTOS: 生成带过期时间的 GET 预签名 URL
    FwH-->>Mirror: HTTP 302 重定向到 TOS 预签名地址
    Mirror->>VolcTOS: 下载固件并校验升级
    Mirror-->>DeviceH: MQTT 上报 success(新版本号)
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [handler.go](file:///home/yang/mojing/mojing-backend/internal/firmware/handler.go) | `Handler`, `New`, `Register`, `latest`, `startOTA` | 小程序端固件版本比对检查与触发 OTA 升级 |
| [tos.go](file:///home/yang/mojing/mojing-backend/internal/firmware/tos.go) | `firmwareStore`, TOS 懒加载与固件包上传/预签名封装 | 隔离固件存储桶配置与签名逻辑 |
| [download.go](file:///home/yang/mojing/mojing-backend/internal/firmware/download.go) | 公开/短链固件下载重定向处理器 | 校验 release 存在性与可用性后 302 跳转至 TOS 预签名 URL |
| [vendor_release.go](file:///home/yang/mojing/mojing-backend/internal/firmware/vendor_release.go) | `PublishArtifact`, `StartOTARelease` | 供 `internal/vendor` 调用的固件发布与定点推送能力 |

---

## 4. 结构体 / 类与字段参数详解

### `Handler`（[handler.go](file:///home/yang/mojing/mojing-backend/internal/firmware/handler.go#L29-L42)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `pool` | `*pgxpool.Pool` | 读写 `devices`、`firmware_releases`、`device_commands`、`media_assets` |
| `devices` | `*device.Handler` | 复用设备绑定校验与指令下发能力 |
| `cfg` | `config.Config` | 读取 `VolcTOS` 与 `StableMediaBaseURL` |
| `tosOnce` / `tosCached` / `tosErr` | `sync.Once` 等 | 线程安全懒加载 TOS 客户端，未配置 TOS 时不影响服务启动 |

---

## 5. 核心函数与方法逐一剖析

1. **`Register`** ([handler.go](file:///home/yang/mojing/mojing-backend/internal/firmware/handler.go#L50-L53))
   - 挂载 `GET /devices/:device_id/firmware/latest` 与 `POST /devices/:device_id/firmware/ota`（限定 `source` 只能为空或 `"app"`）。
2. **`download.go` 短链 302 机制**
   - MQTT 控制指令载荷受长度限制且固件下载可能跨越较长时间，不直接在 MQTT 里下发临时预签名长串，而是下发固定短链 `/api/mojing/firmware/releases/:release_id/download`，设备真正开始下载时才动态换取最新时效的 302 TOS URL。

---

## 6. 设计原则与架构思路

- **短链动态签名**：既减小 MQTT 下行指令包体积，又解决用户延迟点击或设备重启重试导致预签名过期的难题。
- **存储懒加载与局部降级**：与 `media` 一致使用 `sync.Once` 懒初始化 TOS，保持无存储测试环境可运行。

---

## 7. 生产防坑指南

1. **OTA 指令幂等与版本回滚保护**：触发 OTA 前应比对目标版本与设备当前 `current_firmware_version` 及正在进行中的升级指令，防止重复下发导致设备反复重启。
2. **固件完整性校验**：下发载荷中应包含固件文件大小与 SHA-256 校验和，供设备端下载完刷写前核验。

---

## 8. 高频面试八股关联

- **OTA 升级二阶段状态反馈（`accepted` -> `success`/`failed`）**：大文件下载与刷机耗时较长，必须通过中间态 `accepted` 刷新指令超时窗口，避免后端误判指令超时。
