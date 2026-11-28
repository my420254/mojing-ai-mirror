# Mojing Agent

Mojing Agent 是魔镜业务一体化的智能体服务（底层大模型网关/运行时底座与上层护肤 Agent 业务同仓收口），基于 Python 3.14（`.venv`）+ FastAPI + Uvicorn 运行，负责主对话编排、场景子流程、上下文与记忆管理及异步重任务调度。

- 领域语言与边界：[GLOSSARY.md](./GLOSSARY.md)
- 开发工作流与 Skill 调度：[DEV_WORKFLOW.md](../DEV_WORKFLOW.md)
- 系统边界与已核实缺口：[docs/AGENT_ARCHITECTURE.md](./docs/AGENT_ARCHITECTURE.md)
- 架构决策记录：[docs/adr/](./docs/adr/)
- 评测红线与监控指标：[docs/EVAL_AND_PRODUCTION_ACCEPTANCE.md](./docs/EVAL_AND_PRODUCTION_ACCEPTANCE.md)

## 统一接入与端口

- **Agent 入口**：`POST http://127.0.0.1:8003/agent/ingress`
  - App / 小程序：`delivery.format=mojing`
  - 硬件魔镜端：`delivery.format=openai_compatible`
  - 后台主动触达：`message_type=system_activation`
- **健康检查与指标**：`GET http://127.0.0.1:8003/health`、`GET http://127.0.0.1:8003/metrics`
- **Go 后端与网关（`mojing-backend`）**：网关监听 `:8000`（`GET /gateway/health` 返回 200，`GET /health` 返回 404，业务路由在 `/api/mojing`），`mojing-server` `:8011`，`mojing-worker` `:8012`;修改 Go 后运行 `cd /home/yang/mojing/mojing-backend && bash scripts/dev_stack.sh reload`。

## 技术栈

- Python 3.14（项目本地 `.venv`）+ FastAPI / Uvicorn + Pydantic v2
- 自研回合编排与运行时（`turn_orchestrator` + `MojingSessionLoop` + `ToolExecutionRuntime`；高危写操作统一走服务端 `backend.hitl_approvals` + 0-Token 原子裁决）
- PostgreSQL（`:15432`，库名 `Mojing`，含引擎级 `acquire_readonly` 只读隔离）+ Redis（`:6379`，会话锁、限流、热点读缓存 Cache-Aside 与内部 Streams）
- Kafka（硬件对话通道与 Outbox + `.dlq`）
- Langfuse + Prometheus

## 目录结构

```text
.
├── Mojing/
│   ├── api/            # FastAPI 路由、/agent/ingress、composition 装配
│   ├── agent/          # 主对话编排（turn_orchestrator）、三档语义路由、后置处理与肤质护栏
│   ├── context/        # 上下文组装与 4 段锚点压缩（assembler / compressor / providers）
│   ├── memory/         # 统一记忆存储、因果账本、事实抽取与产品实体召回
│   ├── safety/         # 不可信输入隔离（untrusted）与流式内容门禁（stream_gate）
│   ├── harness/        # 工具门禁（tool_gates）、前置校验（readiness）与 Hook 生命周期
│   ├── infra/          # Redis Cache-Aside、限流、熔断器、日配额、出域 PII 脱敏与观测指标
│   ├── llm/            # 模型网关适配（VolcengineChatModel）与统一出域脱敏拦截
│   ├── rag/            # Docling + LlamaIndex 文档入库与 PG 混合检索（PersonalRagStore）
│   ├── runtime/        # PG Outbox（outbox.py）、executors、task_queue、MojingSessionLoop
│   ├── skills/         # 5 个按需场景 SKILL.md（4 主 Agent 状态机 + 1 子代理）
│   ├── subagent/       # 深度报告、肌肤日记、Dream、统一服务端硬 HITL（cabinet_hitl）
│   ├── tools/          # MojingToolRegistryFactory 按回合装配的无状态工具（InjectedToolArg）
│   └── workspace/      # App / 硬件端分离的系统提示词与合规约束
├── docs/               # AGENT_ARCHITECTURE.md、EVAL_AND_PRODUCTION_ACCEPTANCE.md 与 adr/
├── eval/               # 黄金集、基准脚本与报告
├── script/             # 本地启停脚本（start_local_agent.sh / stop_local_agent.sh）
└── tests/              # pytest 自动化测试套件
```

## 本地启动与停止（唯一运行契约）

`mojing-backend/scripts/dev_stack.sh` 的 `up_agent` 与本地手动启停统一使用仓库脚本（自动拉起本机 Postgres 隧道、启用 `--reload`、日志写入 `script/run/logs/<YYYY-MM-DD>/local-agent.log`）：

```bash
cd /home/yang/mojing/mojing_agent
./script/stop_local_agent.sh
./script/start_local_agent.sh 8003
```

> `start_local_agent.sh` 在已有 PID 存活时会拒绝重复启动，重启必须先执行 `./script/stop_local_agent.sh`。

核验健康与本次启动日志：

```bash
curl --noproxy '*' -m 3 -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8003/health
tail -n 50 script/run/logs/$(date +%Y-%m-%d)/local-agent.log
```

## 常用测试命令

```bash
cd /home/yang/mojing/mojing_agent
PYTHONPATH=/home/yang/mojing/mojing_agent ./.venv/bin/python -m pytest tests/<目标目录> -q
# 交付全量测试：
PYTHONPATH=/home/yang/mojing/mojing_agent ./.venv/bin/python -m pytest tests/ -q
```

## 安全约束

- `.env` 已排除在版本控制外，只允许 `source`，严禁打印或提交密钥、DSN、手机号、验证码、租户 UUID 或签名媒体 URL。
