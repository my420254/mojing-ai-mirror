# 魔镜 Agent 系统边界与现状（C4 L1/L2 + 已核实缺口）

> 定位索引：运行与端口契约见 [README.md](../README.md)；领域边界见 [GLOSSARY.md](../GLOSSARY.md)；架构决策见 [docs/adr/](./adr/)；评测脚本与监控指标见 [EVAL_AND_PRODUCTION_ACCEPTANCE.md](./EVAL_AND_PRODUCTION_ACCEPTANCE.md)。

## 一、实际请求与异步任务链路（仅含源码已接通路径）

```mermaid
flowchart TD
    UserNode["用户 (App / 小程序 / 硬件魔镜)"] --> GatewayNode["mojing-backend 网关 (:8000) / Go (:8011 / :8012)"]
    GatewayNode --> AgentIng["FastAPI 接入 (:8003 /agent/ingress)<br/>rate_limiter + session_guard + turn_runner"]
    AgentIng --> PreGate["回合前组装 (turn_runner.py)<br/>PG快照 + Redis会话锁 + 条件SkinVault RAG预检索 + StreamSafetyGate/leak_canary"]
    PreGate --> MainConv["主对话自研编排 (turn_orchestrator.py + MojingSessionLoop)<br/>前置纯函数路由: recall / weather / chat / knowledge / action / hard"]
    MainConv --> ToolLoop["tool_gates + readiness + DailyQuota + execution_runtime<br/>MojingToolRegistryFactory / 重复2次拦截 ok=False / verify_turn_factuality"]
    ToolLoop --> PgOutbox["PG Outbox (runtime/outbox.py -> agent.agent_runtime_tasks)<br/>FOR UPDATE SKIP LOCKED + 60s 僵尸回收"]
    PgOutbox --> PyExec["mojing_agent Python outbox_executors (严禁本地假兜底)<br/>测肤 / 深度报告 / 肌肤日记 / 护肤柜调研"]
    PyExec --> KafkaReq["Kafka (*.requested) / 真实外部服务 HTTP 直调"]
    KafkaReq --> ExtWorker["真实外部领域服务 (onrunlab.com) & mojing-worker (:8012)<br/>SkinProcessor / DeepResearch / SkinDiary / SkinVault"]
    ExtWorker --> KafkaDone["完成事件 -> CompletionCoordinator + RuntimeActivationService<br/>同步最新摘要至 USER.md + 完整报告自动按模板入库 PersonalRagStore"]
    MainConv -.-> InternalQ["内部后台轻任务 (PG agent_runtime_tasks + InMemoryTaskQueue + 启动/巡检自愈)<br/>postprocess / obligation_extract / memory_extract / cabinet_product_record / dream"]
    MainConv -.-> ObsSink["观测: /metrics (Prometheus) / Langfuse / agent.token_ledger"]
```

## 二、核心架构决策索引（ADR + 自动核对测试）

| 决策记录 | 锁定结论 | 核对测试 |
|---|---|---|
| [ADR-0001](./adr/ADR-0001-langgraph-postgres-checkpoint.md) | **已演进替代**：原规划主图用 LangGraph，现主对话已全量收口至自研 `turn_orchestrator + MojingSessionLoop`；深度报告、测肤、肌肤日记、护肤柜识别统一调用真实外部服务（**取消本地自建子 Agent 兜底**） | `tests/agent/test_langgraph_orchestration.py` |
| [ADR-0002](./adr/ADR-0002-pg-outbox-kafka-dlq.md) | **已演进收敛**：跨服务四大领域引擎重任务（测肤/深度报告/肌肤日记/产品调研）统一走 PG Transactional Outbox + Kafka + `.dlq`；Agent 内部闭环轻任务（`postprocess` / `memory_extract` / `obligation_extract` / `cabinet_product_record` / `dream`）走 PG `agent_runtime_tasks` DB-First 状态表 + 进程内异步 Worker 池（含 `ScopeLock` 与启动恢复），下线 `RedisTaskQueue`（Redis Streams）与死通道 `subagent_dispatch`；Redis 专职承担 Cache-Aside 热缓存、分布式锁与日配额原子限流 | `tests/runtime/test_outbox_dlq.py`、`tests/infra/test_outbox_dispatcher.py`、`tests/runtime/test_redis_stream_retirement_and_remember.py` |
| [ADR-0003](./adr/ADR-0003-hard-rules-in-code-constants.md) | 资格门禁、日配额阈值（8 / 20）与失败引导文案固化代码常量，模型只写分析正文 | `tests/tools/test_mojing_tool_gates.py`、`tests/infra/test_daily_quota_and_token_ledger.py` |
| [ADR-0004](./adr/ADR-0004-loop-breaker-returns-failure.md) | 重复调用熔断（`repeated_tool_call_loop_breaker`）及拦截回执必须返回 `"ok": False` | `tests/agent/test_parallel_tools.py` |
| [ADR-0005](./adr/ADR-0005-mcp-external-sources-and-tool-consolidation.md) | 外部检索 FastMCP 边界、`cron_schedule` 合并、`InjectedToolArg` 防伪造注入与 4 段锚点压缩 | `tests/mcp/test_external_sources_mcp.py`、`tests/agent/test_cron_schedule_and_injected_args.py`、`tests/agent/test_anchored_compression_and_probes.py` |
| [ADR-0006](./adr/ADR-0006-stateless-tools-redis-idempotency-and-memory-ttl.md) | 纯 Redis fail-closed 写幂等、重任务 Outbox Single-Writer、全量业务工具 `InjectedToolArg` 无状态化、容器级 LLM 连接池复用、`USER.md` TTL 过滤与 `mojing_product_ingredient_lookup` MCP | `tests/infra/test_tool_cache_redis_strict.py`、`tests/runtime/test_executor_single_writer.py`、`tests/tools/test_all_tools_stateless_injected_args.py`、`tests/agent/test_model_pool_and_clean_graph.py`、`tests/agent/test_user_memory_volatile_ttl.py`、`tests/mcp/test_external_sources_mcp.py` |

## 三、按源码核实后的真实缺口（未落地前不写“已实现”）

> 已在近期标准化瘦身与安全加固中收口的项（以当前源码与实跑单测为准）：
> - 主对话已收口至 `Mojing/agent/turn_orchestrator.py` + `MojingSessionLoop`，落地 `verify_turn_factuality` 与流式失败缓冲重校；消息/模型/工具基类已统一收敛至标准 `langchain_core`（`BaseMessage`、`BaseChatModel`、`BaseTool`、`InjectedToolArg`），移除重复手搓基类及 30 个零调用死文件。
> - **统一服务端硬 HITL**：已删除废弃的内存审批桩 `Mojing/harness/approval.py`；删除/替换护肤品工具将 `user_confirmed` 设为 `InjectedToolArg` 对模型物理隐藏，首轮挂单写入 `backend.hitl_approvals`，确认卡片点击或镜前明确口令在 `turn_runner.py` 走 **0-Token 服务端原子裁决**直接落库，并与 `/agent/hitl/approvals/{approval_id}/decide` 统一收口。
> - **数据库引擎级只读隔离与 Redis Cache-Aside**：`PostgresDatabase` 新增 `acquire_readonly(tenant_key=...)`（PG 内核级 `BEGIN TRANSACTION READ ONLY` + 事务局部 `app.current_tenant`）与可选 `AGENT_POSTGRES_READONLY_DSN`；高频只读的 `USER.md` 档案、护肤柜列表与产品防幻觉摘要已通过 `Mojing/infra/user_read_cache.py` 接入 Redis Cache-Aside（随机抖动 TTL + 空值哨兵 + 写后精准 `DEL` + 故障无感回源 PG）。
> - 主 Agent 可见技能已收口为 4 个多轮状态机技能（`deep_report.offer`、`device_connection_help`、`skin_diary.offer_refresh`、`skincare_cabinet`，外加子代理技能 `skin_diary.current_concern_review`），单轮过敏止损与成分禁忌已直接内化至 `workspace/compliance.md`；`SearchSkincareKnowledgeTool` 已注册进 `Mojing/api/composition/agents.py`。
> - `Mojing/context/compressor.py::ContextCompressor` 已升级 4 段结构化锚点迭代摘要、`llm` 失败显式回退；`DocumentContextProvider` 已落地 `USER.md` `expires_at` TTL 过滤与实时定位屏蔽。
> - `deep_report` / `skincare_cabinet` / `skin_diary` 三类重任务 Executor 已全部收口为 Single-Writer（只返回 `TaskExecutionResult` 由 `OutboxDispatcher` 单点写库，MQ 失败严格 fail-closed 重试或入 `.dlq`）。

1. **待清理历史库表（不改已合并迁移，待显式确认后补清理迁移）**
   - 经全库表代码引用审计，`agent.skin_diary_outbox`、`agent.user_safety_ontology` 与 `backend.device_mqtt_inbound_events` 为已停用的历史遗留表（个人安全禁忌与肤况演变已统一收口至 `agent.agent_documents` 下的 `USER.md` + `SKIN_NOTES.md` 双 `.md` 热状态 + `Dream` 睡梦系统离线对账 + `agent.personal_rag_chunks` 原始长报告按需检索三层架构）。
2. **个人面部轻量 RAG 双通道闭环与多用户配套体系**
   - 不引入独立外部知识库平台（WeKnora）；公共护肤问答以 `SOUL.md + compliance.md` 与三端结构化数据为主；
   - 取消本地自建 `DeepResearch` / `SkinDiary` 子 Agent 与本地 VLM 测肤假兜底，统一使用真实外部服务（`skinprocessor-test.onrunlab.com`、`deepresearch-test.onrunlab.com`、`skindiary-test.onrunlab.com`、`skinvault-test.onrunlab.com`）；
   - 个人面部档案复用现有 Postgres `agent.personal_rag_chunks`（`pgvector`）实现**双通道入库**：
     - **通道 A（外部服务生成报告自动入库）**：每次 `SkinProcessor` 测肤或 `DeepResearch` 深度报告完成后，按固定标准模板（含 `detected_at`、五维雷达、局部面部问题、`image_url` 全脸原图与 `face_crop_urls` 部位特写图）自动切块写入该用户的 `agent.personal_rag_chunks`，支撑跨天照片与肤质对比（如“前 5 天的照片和今天照片相比，鼻子黑头和两颊泛红有好转吗”）；
     - **通道 B（小程序「我的 -> 个人皮肤档案」自主上传）**：用户在小程序「我的」页面下方上传自己的面部过敏原斑贴单、VISIA 屏障报告或术后记录（`.pdf / .docx / .md / .txt / .png / .jpg`），经 Go 后端 `/api/mojing/personal-docs/*` 鉴权转发入库同一个 `agent.personal_rag_chunks`；
     - **多用户全套配套数据**：每个测试/演示用户账号的「真实人脸照 -> 外部测肤/深度报告/日记 -> 护肤柜 -> `USER.md` -> 个人面部 RAG 文档」严格配套一致。
