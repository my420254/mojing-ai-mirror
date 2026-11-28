# Mojing Agent

Mojing Agent 是魔镜业务一体化的智能体服务（底层大模型网关/运行时底座与上层护肤 Agent 业务同仓收口），基于 Python 3.14（`.venv`）+ FastAPI + Uvicorn 运行，负责单主 ReAct 对话编排、三档轻量语义路由、唯一三层记忆治理、商品鉴定与异步重任务统一协调。

- 领域语言与边界：[GLOSSARY.md](./GLOSSARY.md)
- 开发工作流与 Skill 调度：[DEV_WORKFLOW.md](../DEV_WORKFLOW.md)
- 系统边界与架构事实源：[docs/AGENT_ARCHITECTURE.md](./docs/AGENT_ARCHITECTURE.md)
- 架构决策记录：[docs/adr/](./docs/adr/)（最新基准见 [ADR-0008](./docs/adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md)）
- 唯一评测入口与监控指标：[docs/EVAL_AND_PRODUCTION_ACCEPTANCE.md](./docs/EVAL_AND_PRODUCTION_ACCEPTANCE.md)

## 统一接入与端口

- **Agent 入口**：`POST http://127.0.0.1:8003/agent/ingress`
  - App / 小程序：`delivery.format=mojing`
  - 硬件魔镜端：`delivery.format=openai_compatible`
  - 后台主动触达：`message_type=system_activation`
- **健康检查与指标**：`GET http://127.0.0.1:8003/health`、`GET http://127.0.0.1:8003/metrics`
- **Go 后端与网关（`mojing-backend`）**：网关监听 `:8000`（`GET /gateway/health` 返回 200，业务路由在 `/api/mojing`），`mojing-server` `:8011`，`mojing-worker` `:8012`；修改 Go 后运行 `cd /home/yang/mojing/mojing-backend && bash scripts/dev_stack.sh reload`。

## 技术栈

- Python 3.14（项目本地 `.venv`）+ FastAPI / Uvicorn + Pydantic v2
- 自研单主回合编排与运行时（`turn_orchestrator` + `MojingSessionLoop` + `ToolExecutionRuntime`；高危写操作走服务端 `backend.hitl_approvals` 0-Token 原子裁决；无 LangGraph、无冗余子代理、无伪 MCP 包装）
- PostgreSQL（`:15432`，库名 `Mojing`，引擎级 `acquire_readonly` 只读隔离 + DB-First 任务表 `agent.agent_runtime_tasks`）+ Redis（`:6379`，会话锁、限流、工具幂等缓存与热点读缓存 Cache-Aside）
- 外部权威领域服务（`SkinProcessor`、`DeepResearch`、`SkinDiary`、`SkinVault`）+ Kafka（硬件对话通道与重任务 Outbox / `.dlq`）
- Langfuse + Prometheus

## 目录结构

```text
.
├── Mojing/
│   ├── api/            # FastAPI 路由、/agent/ingress、composition 装配
│   ├── agent/          # 单主对话编排（turn_orchestrator）、三档语义路由、承诺抽取（cold_path）与肤质护栏
│   ├── context/        # 上下文组装与 4 段锚点压缩（assembler / compressor / providers）
│   ├── memory/         # 唯一三层记忆治理（MemoryKeeper 冲突覆盖、user_doc 确定性槽位更新、单步 memory_extract）
│   ├── safety/         # 不可信输入隔离（untrusted）与流式内容门禁（stream_gate）
│   ├── harness/        # 工具门禁（tool_gates）、前置校验（readiness）与 Hook 生命周期
│   ├── infra/          # Redis Cache-Aside、限流、熔断器、日配额、出域 PII 脱敏与 0-LLM 观测指标
│   ├── llm/            # 模型网关适配（VolcengineChatModel）与统一出域脱敏拦截
│   ├── rag/            # 唯一中文护肤分词器（zh_tokenizer）、三路个人档案入库与 PG 混合检索（PersonalRagStore）
│   ├── runtime/        # PG Outbox、executors、唯一完成态协调器（completions/）、DB-First task_queue
│   ├── services/       # 外部领域引擎客户端与 PG 单一事实源读写适配
│   ├── skills/         # 4 个主 Agent 按需场景只读 SOP SKILL.md
│   ├── subagent/       # 统一服务端硬 HITL 原子裁决（cabinet_hitl.py）
│   ├── tools/          # MojingToolRegistryFactory 按回合装配的无状态原生工具（InjectedToolArg）
│   └── workspace/      # 小程序端 / 硬件端分离的系统提示词与合规约束
├── docs/               # AGENT_ARCHITECTURE.md、EVAL_AND_PRODUCTION_ACCEPTANCE.md 与 adr/
├── eval/               # 冻结黄金集（golden/）、唯一评测主入口（run_convergence_eval.py）、rubrics 与基线报告
├── script/             # 唯一本地启停与架构守卫脚本（start_local_agent.sh / stop_local_agent.sh / run_arch_watchdog.sh）
└── tests/              # pytest 自动化测试套件
```

## 本地启动与停止（唯一运行契约）

`mojing-backend/scripts/dev_stack.sh` 的 `up_agent` 与本地手动启停统一使用 `script/` 下的唯一启停脚本（日志写入 `script/run/logs/<YYYY-MM-DD>/local-agent.log`）：

```bash
cd /home/yang/mojing/mojing_agent
./script/stop_local_agent.sh
./script/start_local_agent.sh 8003
```

核验健康与启动日志：

```bash
curl --noproxy '*' -m 3 -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8003/health
tail -n 50 script/run/logs/$(date +%Y-%m-%d)/local-agent.log
```

## 常用测试与评测命令

```bash
cd /home/yang/mojing/mojing_agent
# 静态架构边界守卫：
bash script/run_arch_watchdog.sh
# 交付全量单测：
PYTHONPATH=/home/yang/mojing/mojing_agent ./.venv/bin/python -m pytest tests/ -q
# 唯一架构评测总控（冒烟 / 单模块 / 全量）：
PYTHONPATH=/home/yang/mojing/mojing_agent ./.venv/bin/python eval/run_convergence_eval.py --mode smoke --module router --out-prefix /tmp/router_smoke
```

## 安全约束

- `.env` 已排除在版本控制外，只允许 `source`，严禁打印或提交密钥、DSN、手机号、验证码、租户 UUID 或签名媒体 URL。
