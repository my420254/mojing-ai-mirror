# Glossary Map

魔镜全栈系统的四个限界上下文与上游外部领域生成引擎索引。

## Contexts

- [Mojing Agent](./mojing_agent/GLOSSARY.md) - 单主 ReAct 护肤对话编排、三层个人记忆与 RAG 检索及异步重任务调度（ADRs：`./mojing_agent/docs/adr/`）
- [Mojing Backend](./mojing-backend/GLOSSARY.md) - 小程序与硬件网关、鉴权与业务读视图、IoT 设备控制及 Kafka 事件投影（ADRs：`./mojing-backend/docs/adr/`）
- [小程序端](./MagicMirrorFrontEndV2/GLOSSARY.md) - 微信小程序屏幕交互、SSE 流式对话、Centrifugo 实时状态卡片与局域网扫码配网（ADRs：`./MagicMirrorFrontEndV2/docs/adr/`）
- [硬件魔镜端](./virtual-mirror/GLOSSARY.md) - 实体魔镜语音交互契约与仿真器，涵盖局域网 AP 配网、MQTT 控制、语音抢占打断与镜面拍照回传（ADRs：`./virtual-mirror/docs/adr/`）

## Relationships

- **小程序端 -> Mojing Backend**: 通过 `/api/mojing/*`（兼容数字业务码信封）与 Centrifugo WebSocket 获取业务视图、聊天会话与实时任务进度。
- **硬件魔镜端 -> Mojing Backend / Mojing Agent**: 通过 MQTT 与 `/internal/*` 同 Mojing Backend 同步设备状态与指令回执；通过流式语音通道与会话打断协议同 Mojing Agent 交互。
- **Mojing Backend <-> Mojing Agent**: 共享同一 PostgreSQL 实例（`backend.*` 与 `agent.*` 按表划分唯一写主权，Mojing Backend 唯一管理全库 DDL 迁移），并通过 HTTP（`/agent/*`、`/internal/agent/*`）与 Kafka（任务状态及硬件对话投影事件）协同。
- **Mojing Agent -> 外部领域生成引擎**: 测肤分析、深度护肤报告、肌肤日记与护肤品成分调研四类专业产物，统一经防腐层委托外部领域生成引擎产出，不在本地模型循环内伪造或兜底生成。
