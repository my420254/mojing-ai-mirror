# `internal/device` 模块文档（硬件全生命周期、配网绑定、MQTT 上下行与远程控制）

> 对应源码（共 24 个核心源文件）：[access.go](file:///home/yang/mojing/mojing-backend/internal/device/access.go)、[activation_internal.go](file:///home/yang/mojing/mojing-backend/internal/device/activation_internal.go)、[agent_command.go](file:///home/yang/mojing/mojing-backend/internal/device/agent_command.go)、[app.go](file:///home/yang/mojing/mojing-backend/internal/device/app.go)、[auth.go](file:///home/yang/mojing/mojing-backend/internal/device/auth.go)、[bind.go](file:///home/yang/mojing/mojing-backend/internal/device/bind.go)、[binding.go](file:///home/yang/mojing/mojing-backend/internal/device/binding.go)、[capture_upload.go](file:///home/yang/mojing/mojing-backend/internal/device/capture_upload.go)、[command_response.go](file:///home/yang/mojing/mojing-backend/internal/device/command_response.go)、[command_wait.go](file:///home/yang/mojing/mojing-backend/internal/device/command_wait.go)、[commands.go](file:///home/yang/mojing/mojing-backend/internal/device/commands.go)、[firmware_sync.go](file:///home/yang/mojing/mojing-backend/internal/device/firmware_sync.go)、[helpers.go](file:///home/yang/mojing/mojing-backend/internal/device/helpers.go)、[mqtt.go](file:///home/yang/mojing/mojing-backend/internal/device/mqtt.go)、[mqtt_inbound.go](file:///home/yang/mojing/mojing-backend/internal/device/mqtt_inbound.go)、[mqtt_inbound_sub.go](file:///home/yang/mojing/mojing-backend/internal/device/mqtt_inbound_sub.go)、[mqtt_local.go](file:///home/yang/mojing/mojing-backend/internal/device/mqtt_local.go)、[pairing.go](file:///home/yang/mojing/mojing-backend/internal/device/pairing.go)、[register_internal.go](file:///home/yang/mojing/mojing-backend/internal/device/register_internal.go)、[registration.go](file:///home/yang/mojing/mojing-backend/internal/device/registration.go)、[reqmap.go](file:///home/yang/mojing/mojing-backend/internal/device/reqmap.go)、[resolve.go](file:///home/yang/mojing/mojing-backend/internal/device/resolve.go)、[snapshot_internal.go](file:///home/yang/mojing/mojing-backend/internal/device/snapshot_internal.go)、[status.go](file:///home/yang/mojing/mojing-backend/internal/device/status.go)

---

## 1. 模块职责与架构图

`internal/device` 是智能魔镜硬件接入的核心控制面与设备资产中心，覆盖从 **扫码配网（`pairing.go`）-> 硬件注册与 HMAC 验签（`registration.go`）-> 激活与主副设备绑定（`activation_internal.go` / `bind.go`）-> 双向 MQTT 状态同步与下行控制指令（`mqtt*.go` / `commands.go`）-> 远程拍照上传（`capture_upload.go`）-> OTA 固件状态同步（`firmware_sync.go`）** 的全链路。

```mermaid
flowchart TB
    MiniApp["微信小程序<br/>RegisterApp (/api/*)"] --> DeviceH["device.Handler"]
    Hardware["物理/虚拟魔镜<br/>RegisterInternal (/internal/*)"] --> DeviceH
    AgentSvc["mojing_agent<br/>agent_command.go"] --> DeviceH
    DeviceH -->|"状态/绑定/指令表"| PgDB["PostgreSQL<br/>devices / user_device_bindings / device_commands"]
    DeviceH -->|"cache.ObtainLock 缓存失效"| RedisCache["cache.Store"]
    DeviceH -->|"下行控制指令"| MqttOut["mqtt_local.go / baiduiot<br/>$iot/<key>/user/command"]
    MqttBroker["MQTT Broker"] -->|"$iot/+/user/status & response"| MqttIn["mqtt_inbound_sub.go<br/>workerPool(32) + WaitGroup + recover()"]
    MqttIn --> DeviceH
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant MiniApp as 微信小程序
    participant DeviceH as device.Handler
    participant Mirror as 物理/虚拟魔镜
    participant MqttSub as mqtt_inbound_sub
    participant PgDB as PostgreSQL

    Note over MiniApp,PgDB: 阶段一：配网、注册与激活绑定
    MiniApp->>DeviceH: POST /device-pairing/sessions -> 获取 pairing_session_id + pairing_token
    MiniApp->>Mirror: 局域网 TCP 写入 Wi-Fi + 配对令牌
    Mirror->>DeviceH: POST /internal/devices/register -> 校验令牌，签发 device_access_token 与 MQTT 三元组
    Mirror->>DeviceH: POST /internal/devices/:id/activate -> 校验 mqtt_online_at 后绑定 owner_user_id

    Note over MiniApp,PgDB: 阶段二：小程序/Agent 下发控制指令与 MQTT 异步回执
    MiniApp->>DeviceH: POST /devices/:id/commands (如 volume_set / capture_photo)
    DeviceH->>PgDB: 插入 device_commands (status="pending")
    DeviceH->>Mirror: MQTT PUBLISH $iot/<key>/user/command
    Mirror-->>MqttSub: MQTT PUBLISH $iot/<key>/user/response (ACK)
    MqttSub->>MqttSub: 无缓冲 workerPool(32) 限并发 + 10s 超时上下文 + recover()
    MqttSub->>DeviceH: MQTTCommandResponse() 更新指令终态与硬件快照
    Note over DeviceH,PgDB: 指令结果写库并通过内存订阅广播（command_wait.go）唤醒长轮询等待方
```

---

## 3. 文件与组件清单（按子域归类）

| 子域 | 文件列表 | 核心职责 |
| :--- | :--- | :--- |
| **路由与外部接口** | `app.go`, `register_internal.go`, `agent_command.go` | 分别挂载小程序 `/api/*`、硬件 `/internal/*`（通过 `InternalDeps` 解耦 `license`/`rtc`）、Agent 语音控镜接口 |
| **配网、注册与绑定** | `pairing.go`, `registration.go`, `activation_internal.go`, `bind.go`, `binding.go`, `auth.go`, `access.go`, `resolve.go` | 配对会话状态机、设备身份鉴权（`deviceAuth`）、唯一主设备（`is_primary`）切换事务、归属权校验（`EnsureBound`） |
| **MQTT 双向通信** | `mqtt.go`, `mqtt_local.go`, `mqtt_inbound.go`, `mqtt_inbound_sub.go` | 本地 Broker（`eclipse/paho.mqtt.golang`）与百度 IoT 适配器（`generateMQTTAuth`）、入站 `status`/`response` 路由、32 并发工作池保护与优雅排空 |
| **指令、拍照与固件** | `commands.go`, `command_wait.go`, `command_response.go`, `capture_upload.go`, `firmware_sync.go`, `snapshot_internal.go`, `status.go` | 指令创建/长轮询唤醒（`command_wait.go`）/超时兜底、拍照预签名下发、OTA 回执升级版本号、设备影子快照聚合 |
| **通用工具** | `helpers.go`, `reqmap.go` | 宽松 JSON 字段提取（`reqString` / `firstText` / `isoPtr`）与内部错误映射 |

---

## 4. 结构体 / 类与字段参数详解

### `InternalDeps`（[register_internal.go](file:///home/yang/mojing/mojing-backend/internal/device/register_internal.go#L24-L28)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `LicenseCredential` | `func(*gin.Context, string, string) (any, error)` | 查询第三方 License 凭证回调，消除 `device` 与 `license` 循环依赖 |
| `LicenseActivate` | `func(*gin.Context, string, string, map[string]any) (any, error)` | 激活设备 License 回调（默认 `volc_rtc`） |
| `RTCCredential` | `func(*gin.Context, map[string]any, RequestMeta) (any, error)` | 签发实时音视频房间 Token 回调，消除与 `rtc` 包循环依赖 |

---

## 5. 核心函数与方法逐一剖析

1. **`StartMQTTSubscriber` & `handleInboundMQTTMessage`** ([mqtt_inbound_sub.go](file:///home/yang/mojing/mojing-backend/internal/device/mqtt_inbound_sub.go#L51-L90+))
   - 使用 `parseDeviceTopic` 严格过滤仅允许 `$iot/<deviceKey>/user/status` 与 `$iot/<deviceKey>/user/response` 四段主题。
   - 对 `status` 主题自动分流：携带任意遥测字段（`battery_percent`、`volume_percent`、`brightness_percent` 等）或固件号走全量 `MQTTState`，纯上线/LWT 遗嘱走轻量 `MQTTPresence`。
   - **三重并发防线**：32 并发工作池（无缓冲任务通道 + `sync.WaitGroup` 优雅排空）限制并发写库数；每条消息独立 `10s` 超时上下文防慢 SQL 占坑；顶层 `defer recover()` 隔离畸形 JSON Panic。
2. **`mergeJSONBody`** ([register_internal.go](file:///home/yang/mojing/mojing-backend/internal/device/register_internal.go#L90+))
   - 使用 `io.LimitReader(c.Request.Body, 1<<20)` 截断超过 1 MiB 的内部请求体，防止畸形大包引发内存放大。
3. **`setDefault`** ([app.go](file:///home/yang/mojing/mojing-backend/internal/device/app.go#L88-L90+))
   - 在同一事务中先把用户所有 `active` 绑定的 `is_primary` 置为 `false`，再把目标设备置为 `true`，确保单用户最多只有一台默认主设备。

---

## 6. 设计原则与架构思路

- **回调注入打破包环（`InternalDeps`）**：`license` 与 `rtc` 需要调用 `device.EnsureBound` 校验设备归属，而 `/internal/devices/:id/*` 路由又挂在 `device` 下，通过函数字段回调注入彻底解除 Go 编译期循环依赖。
- **Paho 网络线程与业务解耦**：`SetOrderMatters(false)` 配合工作信号量，防止慢数据库查询阻塞 MQTT 心跳包导致 Broker 断线踢出。

---

## 7. 生产防坑指南

1. **MQTT 回调阻塞与关停排空**：绝对不能在 `paho` 默认同步回调里直接做耗时 DB 操作，必须投递异步工作池并在退出时等待 `WaitGroup` 排空，防止在途请求访问已关闭的 `pgxpool`。
2. **Broker 重连订阅丢失**：若未在 `OnConnectHandler` 钩子内每次重连自动重新 `Subscribe("$iot/+/user/+")`，Broker 重启后后端会彻底变成“聋子”；同时需校验 `WaitTimeout(5s)` 返回值，避免超时被误记为已订阅。
3. **主设备切换竞态**：`setDefault` 必须放在数据库事务内先清旧再设新，防止并发切换出现两台 `is_primary=true` 的脏数据。

---

## 8. 高频面试八股关联

- **Go 消除包循环依赖的常用手段**：接口倒置（Interface Segregation）、事件回调结构体注入（如 `InternalDeps`）或提取公共基础模型包。
- **有界工作池与优雅停机（Worker Pool + WaitGroup）**：用固定数量的消费者协程读取无缓冲任务通道并用 `sync.WaitGroup` 等待退出，既实现并发背压又能保证退出前不触发连接池关闭竞态。
