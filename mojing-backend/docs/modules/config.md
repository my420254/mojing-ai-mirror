# `internal/config` 模块文档（统一配置中心与环境覆盖）

> 对应源码：[config.go](file:///home/yang/mojing/mojing-backend/internal/config/config.go)、[worker.go](file:///home/yang/mojing/mojing-backend/internal/config/worker.go)

---

## 1. 模块职责与架构图

`internal/config` 是 `mojing-backend` 的配置解析与校验中心。它读取与旧版 HotGo 同构的 YAML 文件（`config/local.yaml`），解析其中的 `env://VAR_NAME` 密钥占位符，并允许进程环境变量覆盖 YAML 配置，同时按二进制角色提供 `Load()`、`LoadDatabase()` 和 `LoadWorker()` 三种按需加载入口。

```mermaid
flowchart LR
    YamlFile["config/local.yaml<br/>HotGo 同构布局"] --> ParseYaml["yaml.Unmarshal"]
    EnvVars["进程环境变量<br/>.env / K8s Secret"] --> ResolveEnv["resolveEnvRefs()<br/>解析 env://NAME"]
    ParseYaml --> ResolveEnv
    ResolveEnv --> Override["环境变量显式覆盖<br/>MOJING_* / DATABASE_*"]
    Override -->|"cmd/mojing-server"| LoadFull["Load() -> Config"]
    Override -->|"cmd/mojing-migrate"| LoadDB["LoadDatabase() -> Postgres"]
    Override -->|"cmd/mojing-worker"| LoadWkr["LoadWorker() -> Worker"]
```

---

## 2. 核心流程时序图

```mermaid
sequenceDiagram
    autonumber
    participant Caller as main()入口
    participant ConfigMod as internal/config
    participant FileSys as config/local.yaml
    participant EnvMap as os.Getenv

    Caller->>ConfigMod: 调用 Load() / LoadDatabase() / LoadWorker()
    ConfigMod->>EnvMap: 检查 MOJING_CONFIG 路径（默认 config/local.yaml）
    ConfigMod->>FileSys: 读取 YAML 原始字节流
    ConfigMod->>ConfigMod: 解析为 rawYAML 结构树
    ConfigMod->>EnvMap: 替换所有 env://VAR_NAME 字段引用
    ConfigMod->>EnvMap: 应用显式环境变量覆盖（如 MOJING_HTTP_ADDR、MOJING_TIME_ZONE）
    ConfigMod->>ConfigMod: 校验必填地址、端口与时间格式
    alt 校验失败
        ConfigMod-->>Caller: 返回明确缺失字段或格式错误
    else 校验通过
        ConfigMod-->>Caller: 返回强类型 Config / Postgres / Worker 结构体
    end
```

---

## 3. 文件与组件清单

| 文件 | 核心符号 | 核心职责 |
| :--- | :--- | :--- |
| [config.go](file:///home/yang/mojing/mojing-backend/internal/config/config.go) | `Config`, `HTTP`, `Postgres`, `Redis`, `Auth`, `Centrifuge`, `Runtime`, `VolcTOS`, `VolcRTC`, `Public`, `DeviceRegistration`, `External`, `Load()`, `LoadDatabase()` | 解析 API 网关与 DB 全量配置、时区（`Asia/Shanghai`）及外部微服务端点 |
| [worker.go](file:///home/yang/mojing/mojing-backend/internal/config/worker.go) | `Worker`, `Kafka`, `StatusConsumer`, `DialogueConsumer`, `FailureWatch`, `LoadWorker()`, `Shadow()` | 解析 Kafka 集群认证、4 路状态流消费者、硬件对话流及卡死探测配置 |

---

## 4. 结构体 / 类与字段参数详解

### `Config` 核心子配置（[config.go](file:///home/yang/mojing/mojing-backend/internal/config/config.go#L31-L100)）

| 字段 | 类型 | 关键配置项 / 默认值 |
| :--- | :--- | :--- |
| `HTTP` | `config.HTTP` | `Addr`（默认 `127.0.0.1:8011`）、`CORSOrigins`、`RequestTimeout`（默认 `10s`） |
| `Postgres` | `config.Postgres` | `URL`（DSN）、`MaxConns`（Server/Worker 默认 `8`，Migrate 默认 `2`） |
| `Redis` | `config.Redis` | `Addr`、`DB`（0~15）、`Password` |
| `Auth` | `config.Auth` | `AgentProjectionToken`、`WechatMiniAppID`、`WechatMiniAppSecret` |
| `Location` | `*time.Location` | 默认 `Asia/Shanghai`（可通过 `MOJING_TIME_ZONE` 覆盖），防止 UTC 容器产生 8 小时时间偏移 |

### `Worker` 核心子配置（[worker.go](file:///home/yang/mojing/mojing-backend/internal/config/worker.go#L17-L100)）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `Mode` | `string` | `ModePrimary`（`"primary"`）或 `ModeShadow`（`"shadow"`），通过 `Shadow()` 方法判断 |
| `TaskTimeout` | `time.Duration` | `MOJING_TASK_TIMEOUT`，默认 `1h` |
| `Consumers` | `[]StatusConsumer` | 含 `Topic`、`ConsumerGroup`、`ConsumerName`（需与旧 HotGo 保持一致以复用幂等表）、`Watch` |
| `HardwareDialogue` | `DialogueConsumer` | 硬件语音对话投影流消费配置 |

---

## 5. 核心函数与方法逐一剖析

1. **`Load()` vs `LoadDatabase()` vs `LoadWorker()`**
   - 按“最小依赖原则”拆分配置加载入口：迁移工具只需 DB 连接串，Worker 无需小程序 AppSecret 与 TOS 密钥，避免因为缺少无关环境变量而启动失败。
2. **`resolveEnvRefs`（`env://` 替换机制）**
   - YAML 文件本身可安全提交到 Git 仓库，所有敏感字段写成 `env://WECHAT_SECRET` 形式，运行时从环境变量读取真实密钥。
3. **`Worker.Shadow() bool`**
   - 一键判断是否处于只读影子模式，决定是否屏蔽写操作、Centrifugo 推送和 DLQ 投递。

---

## 6. 设计原则与架构思路

- **Strangler Fig（绞杀者模式）配置同源**：直接复用 HotGo 的 YAML 节结构（如 `queue.kafka`、`mojing.mq`），使得新老系统可以共用一套基础设施配置平滑切换。
- **十二要素应用（12-Factor App）密钥分离**：配置结构进代码库，密钥走环境变量注入。

---

## 7. 生产防坑指南

1. **时区显式化**：容器化镜像默认时区通常是 UTC，如果依赖 `time.Local` 格式化 `"Y-m-d H:i:s"` 给小程序前端，会导致展示时间少 8 小时；务必保持 `Location` 为 `Asia/Shanghai`。
2. **`ConsumerName` 不可随意改名**：`StatusConsumer.ConsumerName` 是 `backend.mq_consumed_messages` 幂等唯一索引的一部分，切换或改名会导致历史已消费消息在回放时被误判为新消息。

---

## 8. 高频面试八股关联

- **12-Factor 配置管理原则**：配置与代码严格分离，敏感凭证不得硬编码或明文入库。
- **Fail-Fast 启动校验**：在 `main()` 初始化阶段一次性完成全部配置与超时合法性校验，防止请求运行到一半才因配置缺失 panic。
