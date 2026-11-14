# `internal/devicemqtt` 模块文档（百度 IoT Core / 兼容 Broker 动态鉴权三元组生成）

> 对应源码：[auth.go](file:///home/yang/mojing/mojing-backend/internal/devicemqtt/auth.go)

---

## 1. 模块职责与架构图

`internal/devicemqtt` 实现百度天工物联网（`thingidp` 协议）标准的 MQTT 连接鉴权凭据生成，供 `internal/device/mqtt.go` 在建立服务端 MQTT 客户端时计算 `ClientID`、`Username` 与 `Password`。

```mermaid
flowchart LR
    Inputs["输入参数<br/>iotCoreID, deviceKey, deviceSecret, algorithm"] --> GenAuth["devicemqtt.GenerateAuth()"]
    GenAuth -->|"长度 <= 23 字节"| ClientID["AuthInfo.ClientID"]
    GenAuth -->|"thingidp@... 格式"| Username["AuthInfo.Username"]
    GenAuth -->|"MD5 或 HMAC-SHA256"| Password["AuthInfo.Password"]
    ClientID --> PahoOpts["Paho MQTT ClientOptions"]
    Username --> PahoOpts
    Password --> PahoOpts
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant DeviceMqtt as device/mqtt.go
    participant AuthTool as devicemqtt.GenerateAuth
    participant Broker as MQTT_Broker

    DeviceMqtt->>AuthTool: GenerateAuth(iotCoreID, deviceKey, deviceSecret, algorithm)
    AuthTool->>AuthTool: 规范化 algorithm（空值默认 "MD5"），设 timestamp=0
    AuthTool->>AuthTool: 截断 deviceKey 至最多 23 字节作为 ClientID
    AuthTool->>AuthTool: 拼装 Username = "thingidp@<iotCoreID>|<deviceKey>|0|<algorithm>"
    AuthTool->>AuthTool: 计算 Password = MD5 或 HMAC-SHA256("<deviceKey>&0&<algorithm><deviceSecret>")
    AuthTool-->>DeviceMqtt: 返回 AuthInfo
    DeviceMqtt->>Broker: MQTT CONNECT (ClientID, Username, Password)
```

---

## 3. 文件与组件清单

| 组件 / 符号 | 类型 | 位置 | 核心职责 |
| :--- | :--- | :--- | :--- |
| `AuthInfo` | 结构体 | [auth.go](file:///home/yang/mojing/mojing-backend/internal/devicemqtt/auth.go#L20-L29) | 封装 `ClientID`、`Username`、`Password` 与 `Timestamp` |
| `GenerateAuth` | 导出函数 | [auth.go](file:///home/yang/mojing/mojing-backend/internal/devicemqtt/auth.go#L40-L60+) | 按 `thingidp` 协议计算 MD5 或 HMAC-SHA256 认证三元组 |

---

## 4. 结构体 / 类与字段参数详解

### `AuthInfo`（[auth.go](file:///home/yang/mojing/mojing-backend/internal/devicemqtt/auth.go#L20-L29)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `ClientID` | `string` | 受 MQTT 3.1 规范限制截断至最多 23 字节 |
| `Username` | `string` | `thingidp@<iotCoreID>|<deviceKey>|<timestamp>|<algorithm>` |
| `Password` | `string` | 十六进制小写签名串（MD5 摘要或 HMAC-SHA256） |
| `Timestamp` | `int64` | 固定为 `0`（不校验时间窗口，避免端云时钟漂移鉴权失败） |

---

## 5. 核心函数与方法逐一剖析

1. **`GenerateAuth(iotCoreID, deviceKey, deviceSecret, algorithm)`** ([L40-L60+](file:///home/yang/mojing/mojing-backend/internal/devicemqtt/auth.go#L40-L60+))
   - **算法兼容**：大小写不敏感，默认 `"MD5"`，支持 `"SHA256"`（使用 `deviceSecret` 作为密钥做 HMAC-SHA256）。
   - **签名原文细节**：`"<deviceKey>&<timestamp>&<algorithm><deviceSecret>"`，注意 `algorithm` 与 `deviceSecret` 之间**无分隔符**，严格匹配百度 IoT Core 文档。

---

## 6. 设计原则与架构思路

- **纯函数无状态计算**：不依赖数据库或环境变量，输入确定则输出确定，极易通过单元测试覆盖签名向量的字节级准确性。

---

## 7. 生产防坑指南

1. **MQTT 3.1 ClientID 23 字节硬限制**：UUID 或长 `deviceKey` 若不截断直接传给部分严格遵守 MQTT 3.1 标准的 Broker，会收到 `0x02 Identifier Rejected` 拒绝连接。
2. **时钟漂移导致鉴权失败**：IoT 设备（尤其刚上电未完成 NTP 校时的硬件）时钟可能不准，固定使用 `timestamp=0` 的静态派生模式可避免大量设备半夜断连。

---

## 8. 高频面试八股关联

- **HMAC-SHA256 vs 普通哈希拼接（MD5(secret + msg)）**：普通拼接在部分算法上存在长度扩展攻击风险，而 HMAC 通过内外双层填充密钥从密码学结构上免疫长度扩展攻击。
