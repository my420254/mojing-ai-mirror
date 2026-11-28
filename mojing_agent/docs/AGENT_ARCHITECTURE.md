# 魔镜 Agent 系统边界与现状（C4 L1/L2 + 唯一架构事实源）

> 定位索引：运行与端口契约见 [README.md](../README.md)；领域边界见 [GLOSSARY.md](../GLOSSARY.md)；架构决策见 [docs/adr/](./adr/)（现行基准见 [ADR-0008](./adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md)）；评测主入口与监控指标见 [EVAL_AND_PRODUCTION_ACCEPTANCE.md](./EVAL_AND_PRODUCTION_ACCEPTANCE.md)。

## 一、实际请求与异步任务链路（仅含真实生效路径）

```mermaid
flowchart TD
    UserNode["用户 (微信小程序 / 硬件魔镜)"] --> GatewayNode["mojing-backend 网关 (:8000) / Go (:8011 / :8012)"]
    GatewayNode --> AgentIng["FastAPI 接入 (:8003 /agent/ingress)<br/>rate_limiter + session_guard + turn_runner (0-Token HITL 原子裁决)"]
    AgentIng --> RouterNode["三档一次性轻量语义路由 (router.py + semantic_router.py)<br/>chat (Mini 0工具) / standard (Lite 6常驻+按需) / hard (Pro 复杂推理)"]
    RouterNode --> ContextNode["三层记忆与上下文装配 (assembler.py + compressor.py)<br/>L1 USER.md 常驻红线画像 (守住 Prefix Cache) + 天气/就绪态预取 + L2 滑窗4段锚点"]
    ContextNode --> ToolLoop["单主 ReAct 循环 (turn_orchestrator.py + MojingSessionLoop)<br/>原生 ToolExecutionRuntime + InjectedToolArg + 重复2次拦截 + verify_turn_factuality"]
    ToolLoop -->|"显式记住约束/偏好"| RememberNode["RememberTool -> MemoryKeeper + user_doc<br/>确定性同步更新 L1 USER.md 槽位 + L3 agent_memories supersede"]
    ToolLoop -->|"按需调用 retrieve_evidence"| L3Store["L3 归档与证据检索<br/>agent_memories (仅 active 状态) + personal_rag_chunks (PG 三路混合 + CRAG)"]
    ToolLoop --> PgOutbox["PG Outbox (runtime/outbox.py -> agent.agent_runtime_tasks)<br/>FOR UPDATE SKIP LOCKED + 60s 僵尸回收"]
    PgOutbox --> PyExec["mojing_agent Python outbox_executors (Single-Writer)<br/>测肤 / 深度报告 / 肌肤日记 / 护肤柜鉴品 (有图+纯文字统一 SkinVault)"]
    PyExec --> ExtEngine["外部权威领域服务 (HTTP 直连 / Kafka *.requested + *.dlq)<br/>SkinProcessor / DeepResearch / SkinDiary / SkinVault (/api/v2/cabinet/recognize)"]
    ExtEngine --> UnifiedCoord["唯一完成态协调器 (Mojing/runtime/completions/*)<br/>落库 PG 单一事实源 + 报告/日记切块入库 + ObligationDispatcher + 卡片唤醒"]
    ToolLoop -.-> InternalQ["内部后台轻任务 (PG agent_runtime_tasks + InMemoryTaskQueue + 启动/巡检自愈)<br/>obligation_extract / 滑窗淘汰单步 memory_extract / skin_profile_sync / cabinet_product_record"]
    ToolLoop -.-> ObsSink["观测: /metrics (Prometheus) / Langfuse (0-LLM 确定性打分) / agent.token_ledger"]
```

## 二、核心架构决策索引（ADR）

| 决策记录 | 当前有效结论 |
|---|---|
| [ADR-0001](./adr/ADR-0001-langgraph-postgres-checkpoint.md) | 主对话采用轻量自研编排（`turn_orchestrator + MojingSessionLoop`），护肤柜删/替高危写操作走 `backend.hitl_approvals` 0-Token 服务端原子裁决；所有历史 LangGraph 图与子智能体已由 [ADR-0008](./adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md) 彻底清零。 |
| [ADR-0002](./adr/ADR-0002-pg-outbox-kafka-dlq.md) | 四大外部重任务统一走 PG Transactional Outbox，无论经 HTTP 直连还是 Kafka 状态回调，完成后一律汇聚至 `Mojing/runtime/completions/` 唯一协调器；内部轻任务仅保留 `obligation_extract`、`memory_extract`、`skin_profile_sync`、`cabinet_product_record`。 |
| [ADR-0003](./adr/ADR-0003-hard-rules-in-code-constants.md) | 资格门禁、日配额阈值（8 / 20）与失败引导文案固化代码常量，模型只写分析正文。 |
| [ADR-0004](./adr/ADR-0004-loop-breaker-returns-failure.md) | 同轮重复调用熔断与拦截回执统一返回 `"ok": False`。 |
| [ADR-0005](./adr/ADR-0005-mcp-external-sources-and-tool-consolidation.md) | 保留工具合并、冻结黄金集 `eval/scoring.py` 双向适配、`InjectedToolArg` 强制剥离注入与 4 段锚点压缩；伪 MCP 包装层已下线。 |
| [ADR-0006](./adr/ADR-0006-stateless-tools-redis-idempotency-and-memory-ttl.md) | 保留纯 Redis fail-closed 写幂等、重任务 Outbox Single-Writer、全量业务工具无状态 `InjectedToolArg`、LLM 连接池复用与 `USER.md` `expires_at` / 坐标过滤。 |
| [ADR-0007](./adr/ADR-0007-offline-compiled-ontology-and-llm-wiki.md) | **已由 [ADR-0008](./adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md) 替代**：废除 `SKIN_NOTES.md` 常驻前缀与 `DreamSubagent`。 |
| [ADR-0008](./adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md) | **现行唯一基准**：① 唯一三层记忆（下线 `DreamSubagent` 与每轮后台 `PostprocessHook` 双写器，对话态 `USER.md` 唯一收敛至 `RememberTool` 确定性同步写入）；② 商品鉴定有图（`https://` 与 `base64`，严格防自拍串图）与纯文字商品名统一接入权威 `SkinVault /api/v2/cabinet/recognize` 并保持本地 PG 单一事实源；③ 传输与完成态解耦至唯一 `CompletionCoordinator`；④ 全仓唯一中文分词器 `zh_tokenizer.py` 与唯一评测入口 `eval/run_convergence_eval.py`。 |

## 三、架构约束小结（供开发与验收核对）

1. **Prefix Cache 铁律**：常驻 6 核心工具（`retrieve_evidence`、`search_skincare_knowledge`、`load_skill`、`list_skincare_cabinet`、`query_weather`、`check_runtime_status`）的 OpenAI JSON Schema 指纹保持恒定；稳定前缀仅注入 `SOUL.md` 与低频更新的 `USER.md`，禁止注入 `SKIN_NOTES.md` 或动态时间戳。
2. **单一事实源与模块唯一性**：
   - `USER.md` 对话态写入唯一归口 `RememberTool`（`Mojing/memory/user_doc.py`），禁止后台每轮跑 LLM 覆写；
   - 异步完成态处理唯一归口 `Mojing/runtime/completions/`（已清除单数同名死包 `Mojing/runtime/completion/`）；
   - 中文分词唯一归口 `Mojing/rag/zh_tokenizer.py`；
   - 离线评测执行唯一归口 `eval/run_convergence_eval.py`（离线 LLM Judge 位于 `eval/rubrics.py`，不混入生产 `Mojing/infra/`）。
3. **数据库与迁移红线**：不修改已合并的 SQL 迁移文件；历史停用表在未获显式确认前仅停用代码读写，不在运行时执行任何 DDL。
