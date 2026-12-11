# 魔镜 Agent 系统边界与现状（C4 L1/L2 + 唯一架构事实源）

> 定位索引：运行与端口契约见 [README.md](../README.md)；领域边界见 [GLOSSARY.md](../GLOSSARY.md)；架构决策见 [docs/adr/](./adr/)（现行基准见 [ADR-0008](./adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md)）；评测主入口与监控指标见 [EVAL_AND_PRODUCTION_ACCEPTANCE.md](./EVAL_AND_PRODUCTION_ACCEPTANCE.md)。

## 一、实际请求与异步任务链路（仅含真实生效路径）

```mermaid
flowchart TD
    UserNode["用户 (微信小程序 / 硬件魔镜)"] --> GatewayNode["mojing-backend 网关 (:8000) / Go (:8011 / :8012)"]
    GatewayNode --> AgentIng["FastAPI 接入 (:8003 /agent/ingress)<br/>rate_limiter + session_guard + turn_runner (0-Token HITL 原子裁决)"]
    AgentIng --> RouterNode["三档一次性轻量语义路由 (router.py + semantic_router.py)<br/>chat (独立 agent_chat_mini 缓存槽 0工具) / standard (6常驻+按需) / hard (Pro 复杂推理)"]
    RouterNode --> ContextNode["三层认知记忆与 STABLE/WARM/HOT 装配 (assembler.py + compressor.py)<br/>STABLE 四层深提示词 + WARM 准静态置前 (USER.md/护肤柜/压缩锚点/记忆 -> 时间/金丝雀)"]
    ContextNode --> ToolLoop["单主 ReAct 循环 (turn_orchestrator.py + MojingSessionLoop + TurnHook)<br/>TurnHook (医疗红线/预算护栏/PII脱敏) + ToolExecutionRuntime + verify_turn_factuality"]
    ToolLoop -->|"显式记住约束/偏好"| RememberNode["RememberTool -> MemoryKeeper (PG 事务锁 + >=0.90 近邻归并)<br/>确定性同步更新长期记忆 USER.md + 情景记忆 agent_memory_entries"]
    ToolLoop -->|"按需调用 retrieve_evidence"| L3Store["证据与情景记忆检索 (acquire_readonly)<br/>agent_memory_entries (向量+显著性+词法三路粗召回) + personal_rag_chunks (rerank_min_rows=2 + CRAG)"]
    ToolLoop --> PgOutbox["PG Outbox (runtime/outbox.py -> agent.agent_runtime_tasks)<br/>FOR UPDATE SKIP LOCKED + 60s 僵尸回收"]
    PgOutbox --> PyExec["mojing_agent Python outbox_executors (Single-Writer)<br/>测肤 / 深度报告 / 肌肤日记 / 护肤柜鉴品 (统一读写 backend.media_assets 与 SkinVault)"]
    PyExec --> ExtEngine["外部权威领域服务 (HTTP 直连 / Kafka *.requested + *.dlq)<br/>SkinProcessor / DeepResearch / SkinDiary / SkinVault (/api/v2/cabinet/recognize)"]
    ExtEngine --> UnifiedCoord["唯一完成态协调器 (Mojing/runtime/completions/*)<br/>落库 PG 单一事实源 + 报告/日记切块入库 + ObligationDispatcher + 卡片唤醒"]
    ToolLoop -.-> InternalQ["内部后台轻任务 (PG agent_runtime_tasks + InMemoryTaskQueue + 启动/巡检自愈)<br/>滑窗淘汰单步 memory_extract / skin_profile_sync / cabinet_product_record"]
    ToolLoop -.-> ObsSink["观测: 全链路唯一 Go UUIDv7 X-Trace-Id / Prometheus / Langfuse / agent.token_ledger"]
```

## 二、核心架构决策索引（ADR）

| 决策记录 | 当前有效结论 |
|---|---|
| [ADR-0001](./adr/ADR-0001-langgraph-postgres-checkpoint.md) | 主对话采用轻量自研编排（`turn_orchestrator + MojingSessionLoop + TurnHook`），护肤柜拍平为 `ListSkincareCabinetTool` + `MutateSkincareCabinetTool` 两枚工具，删/替高危写操作走 `backend.hitl_approvals` 0-Token 服务端原子裁决；所有历史 LangGraph 图与子智能体已由 [ADR-0008](./adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md) 彻底清零。 |
| [ADR-0002](./adr/ADR-0002-pg-outbox-kafka-dlq.md) | 四大外部重任务统一走 PG Transactional Outbox，无论经 HTTP 直连还是 Kafka 状态回调，完成后一律汇聚至 `Mojing/runtime/completions/` 唯一协调器；内部轻任务仅保留 `memory_extract`、`skin_profile_sync`、`cabinet_product_record`（已彻底下线 `obligation_extract` 后台猜谜抽取，串联回调唯一由前台显式 `after_complete` 参数确定性绑定）。 |
| [ADR-0003](./adr/ADR-0003-hard-rules-in-code-constants.md) | 资格门禁、日配额阈值（8 / 20）与失败引导文案固化代码常量，模型只写分析正文。 |
| [ADR-0004](./adr/ADR-0004-loop-breaker-returns-failure.md) | 同轮重复调用熔断与拦截回执统一返回 `"ok": False`。 |
| [ADR-0005](./adr/ADR-0005-mcp-external-sources-and-tool-consolidation.md) | 保留工具合并、冻结黄金集 `eval/scoring.py` 双向适配、`InjectedToolArg` 强制剥离注入与 4 段锚点压缩；伪 MCP 包装层与 6 个未注册护肤柜内部包装死类已清理。 |
| [ADR-0006](./adr/ADR-0006-stateless-tools-redis-idempotency-and-memory-ttl.md) | 保留纯 Redis fail-closed 写幂等、重任务 Outbox Single-Writer、全量业务工具无状态 `InjectedToolArg`、LLM 连接池复用与 `USER.md` `expires_at` / 坐标过滤。 |
| [ADR-0007](./adr/ADR-0007-offline-compiled-ontology-and-llm-wiki.md) | **已由 [ADR-0008](./adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md) 替代**：废除 `SKIN_NOTES.md` 常驻前缀与 `DreamSubagent`。 |
| [ADR-0008](./adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md) | **现行唯一基准**：① 唯一三层认知记忆（工作记忆 / 情景记忆 / 长期语义记忆，下线 `DreamSubagent` 与后台双写器，对话态 `USER.md` 唯一收敛至 `RememberTool` 确定性同步写入，并发写由 PG `pg_advisory_xact_lock` 与 `>= 0.90` 近邻归并保护）；② 商品鉴定有图与纯文字商品名统一接入权威 `SkinVault /api/v2/cabinet/recognize` 并保持本地 PG 单一事实源；③ 媒体资产统一收敛至 `backend.media_assets`（`000006_converge_agent_media_assets.up.sql`），全链路追踪与服务端实体主键统一为 `UUIDv7`；④ 传输与完成态解耦至唯一 `CompletionCoordinator`，唯一中文分词器 `zh_tokenizer.py`，唯一评测入口 `eval/run_convergence_eval.py`。 |

## 三、架构约束小结（供开发与验收核对）

1. **Prefix Cache 铁律与 `STABLE / WARM / HOT` 物理排布**：
   - `STABLE` 静态前缀仅注入正交去重后的四层深提示词（`SOUL.md` + `Agent.md` + `TOOL.md` + `compliance.md`，常驻体积缩减 `>55%`）、Skill 目录摘要与常驻 6 核心工具（`retrieve_evidence`、`search_skincare_knowledge`、`load_skill`、`list_skincare_cabinet`、`query_weather`、`check_runtime_status`）；全轮次统一经由 `_run_agent_loop` 直通完整上下文与确定性安全护栏（已通过 Unhobbling 减法彻底撤除旧 `_run_chat_lane` 与 `chat_mini_llm` 截断旁路，常规轮走 `lite_llm`，复杂 `HARD` 轮走 `llm` Pro）；
   - `WARM` 槽位实行“淘汰优先级”与“物理渲染顺序”分离：渲染时将准静态块（`USER.md`、`skincare_cabinet_warm`、`anchored_compression`、`personal_memory`）置于前部，把每轮必变的 `current_time` 与 `leak_canary` 压至 `WARM` 末尾（预算裁剪时 `leak_canary` 仍具最高存活权），禁止注入 `SKIN_NOTES.md`。
2. **单一事实源、横切拦截与模块唯一性**：
   - Go 网关 `internal/httpx/middleware.go` 是公网入口唯一 `UUIDv7` `X-Trace-Id` 签发点（剥离外部伪造头并回写响应头），前端严禁自造 `X-Trace-Id`；Go 与 Python 新建数据库实体主键统一采用 `UUIDv7`；
   - 会话图片与分析媒体资产唯一归口 `backend.media_assets`（由 `000006_converge_agent_media_assets.up.sql` 增量收敛）；
   - 回合级安全拦截唯一归口 `Mojing/runtime/turn_hooks.py`（`AcuteMedicalRedlineHook`、`TurnBudgetGuardrailHook`、`PiiInputMaskingHook`，覆盖 `CHAT / STANDARD / HARD` 全车道）；
   - `USER.md` 对话态写入唯一归口 `RememberTool`（`Mojing/memory/user_doc.py`），禁止后台每轮跑 LLM 覆写；
   - 异步完成态处理唯一归口 `Mojing/runtime/completions/`；中文分词唯一归口 `Mojing/rag/zh_tokenizer.py`；离线评测执行唯一归口 `eval/run_convergence_eval.py`（离线 LLM Judge 位于 `eval/rubrics.py`，不混入生产 `Mojing/infra/`）。
3. **数据库与迁移红线**：严禁修改已合并的 `000001~000005` 历史 SQL 迁移文件；不在业务查询热路径重复执行运行时 DDL。
