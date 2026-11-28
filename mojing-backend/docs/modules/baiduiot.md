# `internal/baiduiot` 模块文档（百度天工物联网核心 OpenAPI 客户端）

> 对应源码：[client.go](file:///home/yang/mojing/mojing-backend/internal/baiduiot/client.go)

---

## 1. 模块职责与架构图

`internal/baiduiot` 负责在设备预注册/配网阶段对接百度天工物联网核心（Baidu IoT Core）OpenAPI，为魔镜硬件申请或同步独立的 IoT 设备身份、设备密钥与 Broker 接入参数。

```mermaid
flowchart LR
    DeviceReg["internal/device/registration.go"] -->|"Register / Query / Publish"| BaiduCli["baiduiot.Client"]
    BaiduCli -->|"deviceNamePattern 校验"| ValidName["^[A-Za-z0-9_-]{1,40}$"]
    BaiduCli -->|"resty + maxResponseBytes(1MiB)"| BceGateway["BCE v1 签名 Sidecar /<br/>百度 IoT Core OpenAPI"]
    BceGateway -->|"返回 deviceKey / deviceSecret"| DeviceReg
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant RegSvc as device/registration
    participant BaiduCli as baiduiot.Client
    participant BceGW as BCE签名网关/IoT_Core

    RegSvc->>BaiduCli: 调用设备注册/查询/下发指令
    BaiduCli->>BaiduCli: 校验 deviceCode 匹配 ^[A-Za-z0-9_-]{1,40}$
    BaiduCli->>BceGW: HTTP 请求 (BasicAuth AK/SK 透传至签名网关, 10s 超时)
    BceGW-->>BaiduCli: 返回 JSON (限制 maxResponseBytes = 1 MiB)
    BaiduCli-->>RegSvc: 返回 BrokerHost/Port/UseTLS 与设备凭证
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `maxResponseBytes` | 常量 (`1 << 20`) | [client.go](file:///home/yang/mojing/mojing-backend/internal/baiduiot/client.go#L28) | 限制上游 OpenAPI 最大响应体为 1 MiB，防止 OOM |
| `deviceNamePattern` | 正则 | [client.go](file:///home/yang/mojing/mojing-backend/internal/baiduiot/client.go#L32) | 校验设备编码仅含 `1~40` 位 `[A-Za-z0-9_-]`，防止路径注入 |
| `Config` | 配置结构体 | [client.go](file:///home/yang/mojing/mojing-backend/internal/baiduiot/client.go#L35-L58) | 聚合 `Endpoint`、`AccessKey`、`SecretKey`、`IoTCoreID`、`BrokerHost/Port` 等 |
| `ConfigFromEnv` | 工厂函数 | [client.go](file:///home/yang/mojing/mojing-backend/internal/baiduiot/client.go#L60+) | 从环境变量加载百度 IoT Core 配置 |

---

## 4. 结构体 / 类与字段参数详解

### `Config`（[client.go](file:///home/yang/mojing/mojing-backend/internal/baiduiot/client.go#L35-L58)）

| 字段 | 类型 | 默认值 / 说明 |
| :--- | :--- | :--- |
| `Endpoint` | `string` | 百度 IoT Core OpenAPI 或本地 BCE 签名 Sidecar 地址 |
| `IoTCoreID` / `Region` | `string` | 未显式配 `BrokerHost` 时推导 `<IoTCoreID>.iot.<Region>.baidubce.com` |
| `BrokerPort` / `UseTLS` | `int` / `bool` | 默认 `1884`（TLS 端口） |
| `AuthAlgorithm` | `string` | `"MD5"`（默认）或 `"SHA256"` |
| `Timeout` | `time.Duration` | 默认 `10s` |

---

## 5. 核心函数与方法逐一剖析

1. **`ConfigFromEnv`** & **客户端方法**
   - 自动推导默认 `BrokerHost` 并对 `deviceCode` 施加 `deviceNamePattern` 白名单校验，从源头拦截 URL 路径穿越或特殊字符导致的 400 错误。
   - HTTP 客户端设置 10s 超时与 `maxResponseBytes = 1 MiB` 响应上限，防止上游异常响应撑爆服务内存。

---

## 6. 设计原则与架构思路

- **Sidecar 签名解耦**：Go 端通过网关/Sidecar 透传 AK/SK，避免在业务服务内重复实现复杂的 BCE v1 规范签名算法。
- **严格输入白名单**：设备名称在拼入 OpenAPI URL Path 之前先过正则校验。

---

## 7. 生产防坑指南

1. **禁止直连公网百度 OpenAPI**：当前 `call` 使用 BasicAuth 透传 AK/SK 给具备 BCE v1 签名能力的网关/Sidecar；若未部署签名网关直连 `baidubce.com` 会认证失败。
2. **禁止日志打印 `SecretKey`**：配置结构体中敏感字段不得直接 `%+v` 序列化进日志。

---

## 8. 高频面试八股关联

- **Sidecar 代理模式**：将云厂商专有签名、mTLS、限流等基础设施能力下沉到边车进程，保持业务核心代码简洁。
- **URL Path 参数校验防 SSRF / 路径穿越**：外部输入的 `deviceCode` 拼接路径前必须做字符集白名单校验。
