# `mojing-backend` 模块架构与源码精读文档目录

本目录为 Go 后端主服务 **`mojing-backend`** 提供**一模块一文档**的系统级工程剖析，覆盖 3 个可执行入口（`cmd/*`）与全部 34 个内部包（`internal/*`），共 **37 个模块**。

> 注意：原 `internal/devicemqtt/` 已合并入 [device.md](file:///home/yang/mojing/mojing-backend/docs/modules/device.md)（`internal/device/mqtt.go`）。

> 每篇模块文档均严格包含 8 大章节：模块职责与架构图（Mermaid）、核心流程时序图（Mermaid）、文件与组件清单、结构体/字段参数详解、核心函数与方法剖析、设计原则与架构思路、生产防坑指南、高频面试八股关联。

---

## 一、可执行入口（`cmd/*`）

| 模块文档 | 源码目录 | 核心职责 |
| :--- | :--- | :--- |
| [cmd_mojing_migrate.md](file:///home/yang/mojing/mojing-backend/docs/modules/cmd_mojing_migrate.md) | `cmd/mojing-migrate/` | 独立 PostgreSQL Schema 迁移 CLI（`up` / `version` / `force`） |
| [cmd_mojing_server.md](file:///home/yang/mojing/mojing-backend/docs/modules/cmd_mojing_server.md) | `cmd/mojing-server/` | HTTP API 网关、内部 Agent 回调、MQTT 入站订阅主进程 |
| [cmd_mojing_worker.md](file:///home/yang/mojing/mojing-backend/docs/modules/cmd_mojing_worker.md) | `cmd/mojing-worker/` | Kafka 异步任务状态、硬件对话投影、超时巡检与 DLQ 消费进程 |

---

## 二、基础设施与平台底座（`internal/*`）

| 模块文档 | 源码目录 | 核心职责 |
| :--- | :--- | :--- |
| [config.md](file:///home/yang/mojing/mojing-backend/docs/modules/config.md) | `internal/config/` | HotGo YAML 解析、`env://` 密钥替换、时区与 Worker 配置加载 |
| [platform.md](file:///home/yang/mojing/mojing-backend/docs/modules/platform.md) | `internal/platform/` | `slog-context` JSON 日志、`pgxpool` 连接池、`go-redis` 客户端 |
| [httpx.md](file:///home/yang/mojing/mojing-backend/docs/modules/httpx.md) | `internal/httpx/` | Gin 引擎、中间件链、AppJSON/AgentJSON 信封、参数绑定 |
| [ratelimit.md](file:///home/yang/mojing/mojing-backend/docs/modules/ratelimit.md) | `internal/ratelimit/` | Redis Lua 滑动窗口限流与原子固定窗口防爆破计数 |
| [cache.md](file:///home/yang/mojing/mojing-backend/docs/modules/cache.md) | `internal/cache/` | Cache-Aside + Singleflight + 空值哨兵 + TTL 抖动 + Redislock |
| [dbutil.md](file:///home/yang/mojing/mojing-backend/docs/modules/dbutil.md) | `internal/dbutil/` | SQL NULL (`NullText`) 与首非空文本选择（`FirstText`）跨模块工具 |

---

## 三、用户认证、行为与媒体（`internal/*`）

| 模块文档 | 源码目录 | 核心职责 |
| :--- | :--- | :--- |
| [auth.md](file:///home/yang/mojing/mojing-backend/docs/modules/auth.md) | `internal/auth/` | JWT / 微信登录 / 短信验证码 / 账号绑定与手机号换绑 |
| [behavior.md](file:///home/yang/mojing/mojing-backend/docs/modules/behavior.md) | `internal/behavior/` | 前端用户行为埋点校验与批量上报入库 |
| [media.md](file:///home/yang/mojing/mojing-backend/docs/modules/media.md) | `internal/media/` | 火山 TOS 对象存储签名、头像/抓拍上传、下载签名刷新与公开代理 |

---

## 四、对话与智能体桥接（`internal/*`）

| 模块文档 | 源码目录 | 核心职责 |
| :--- | :--- | :--- |
| [chat.md](file:///home/yang/mojing/mojing-backend/docs/modules/chat.md) | `internal/chat/` | 会话管理、消息分页、多模态发送、Agent 消息投影与硬件对话投影 |
| [agent.md](file:///home/yang/mojing/mojing-backend/docs/modules/agent.md) | `internal/agent/` | `mojing_agent` SSE 流消费、上行接入与重试客户端 |
| [agentforward.md](file:///home/yang/mojing/mojing-backend/docs/modules/agentforward.md) | `internal/agentforward/` | 小程序到 `mojing_agent` 的通用 SSE/JSON 透传代理 |

---

## 五、设备 IoT 与硬件生态（`internal/*`）

| 模块文档 | 源码目录 | 核心职责 |
| :--- | :--- | :--- |
| [device.md](file:///home/yang/mojing/mojing-backend/docs/modules/device.md) | `internal/device/` | 设备预注册、扫码配网、双向绑定、MQTT 凭证/上下行、抓拍与远程控制 |
| [baiduiot.md](file:///home/yang/mojing/mojing-backend/docs/modules/baiduiot.md) | `internal/baiduiot/` | 百度天工物接入（IoT Core）设备三元组与下行调用封装 |
| [firmware.md](file:///home/yang/mojing/mojing-backend/docs/modules/firmware.md) | `internal/firmware/` | OTA 固件版本管理、TOS 直传分发与厂商发布同步 |
| [license.md](file:///home/yang/mojing/mojing-backend/docs/modules/license.md) | `internal/license/` | 火山 RTC 等设备端商业 License 激活与配额管理 |
| [rtc.md](file:///home/yang/mojing/mojing-backend/docs/modules/rtc.md) | `internal/rtc/` | 实时音视频通话房间 Token 签发与设备协同退出 |
| [vendor.md](file:///home/yang/mojing/mojing-backend/docs/modules/vendor.md) | `internal/vendor/` | 硬件厂商对接、产线设备校验与后台管理接口 |
| [volcrtc.md](file:///home/yang/mojing/mojing-backend/docs/modules/volcrtc.md) | `internal/volcrtc/` | 火山 RTC 服务端异步事件回调验签与处理 |

---

## 六、异步消息、实时推送与长任务引擎（`internal/*`）

| 模块文档 | 源码目录 | 核心职责 |
| :--- | :--- | :--- |
| [mq.md](file:///home/yang/mojing/mojing-backend/docs/modules/mq.md) | `internal/mq/` | Kafka 消费者组封装、重试退避、DLQ 死信与消费指标 |
| [push.md](file:///home/yang/mojing/mojing-backend/docs/modules/push.md) | `internal/push/` | Centrifugo WebSocket 实时推送客户端与 JWT Token 签发 |
| [realtime.md](file:///home/yang/mojing/mojing-backend/docs/modules/realtime.md) | `internal/realtime/` | 实时通信 Token 颁发、频道鉴权与 WebSocket 反向代理 |
| [dialogue.md](file:///home/yang/mojing/mojing-backend/docs/modules/dialogue.md) | `internal/dialogue/` | 硬件端语音对话 Kafka 事件消费与聊天记录异步落库投影 |
| [card.md](file:///home/yang/mojing/mojing-backend/docs/modules/card.md) | `internal/card/` | 任务进度/结果卡片构建与业务领域事件结构化生成 |
| [tasks.md](file:///home/yang/mojing/mojing-backend/docs/modules/tasks.md) | `internal/tasks/` | 后台任务查询、用户取消/重试与卡片关闭（dismiss）接口 |
| [status.md](file:///home/yang/mojing/mojing-backend/docs/modules/status.md) | `internal/status/` | 幂等消息认领、FOR UPDATE 状态机投影、静默重试与超时扫描 |

---

## 七、美妆垂直域与跨端契约（`internal/*`）

| 模块文档 | 源码目录 | 核心职责 |
| :--- | :--- | :--- |
| [upstream.md](file:///home/yang/mojing/mojing-backend/docs/modules/upstream.md) | `internal/upstream/` | 下游 AI/内容微服务 HTTP 调用与统一读取适配层 |
| [skinanalysis.md](file:///home/yang/mojing/mojing-backend/docs/modules/skinanalysis.md) | `internal/skinanalysis/` | 测肤记录管理、AI 测肤结果卡片投影与详情读取 |
| [skincarecabinet.md](file:///home/yang/mojing/mojing-backend/docs/modules/skincarecabinet.md) | `internal/skincarecabinet/` | 个人化妆柜、护肤品 CRUD 与今日早晚护肤方案 |
| [skindiary.md](file:///home/yang/mojing/mojing-backend/docs/modules/skindiary.md) | `internal/skindiary/` | 肌肤日记记录、富文本/结构化内容解析与历史回溯 |
| [skinphoto.md](file:///home/yang/mojing/mojing-backend/docs/modules/skinphoto.md) | `internal/skinphoto/` | 肌肤照片档案查询与历史对比视图 |
| [deepreport.md](file:///home/yang/mojing/mojing-backend/docs/modules/deepreport.md) | `internal/deepreport/` | 深度护肤报告生成投影、可用性降级与报告阅读 |
| [contract.md](file:///home/yang/mojing/mojing-backend/docs/modules/contract.md) | `internal/contract/` | 全系统 18 个 HTTP/MQ/WS 契约测试套件与端到端回归基线 |
