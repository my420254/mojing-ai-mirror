# ADR-0008: 第一性原理收口——唯一三层记忆、单主 Agent、SkinVault 唯一鉴品源与单一评测入口

- **Status**: Accepted
- **Date**: 2026-11-27

## Context

全仓第一性原理审计发现系统存在“多头写入、双轨分裂、僵尸残留、评测混杂”七类历史包袱：

1. **多头记忆与后台双抽税**：
   - 此前用户信息散落在 `USER.md`、`SKIN_NOTES.md`、`agent.agent_memories`、`agent.memory_ledger` 与 `agent.personal_rag_chunks` 五处；滑窗压缩后既跑 `memory_extract` 又唤醒 `DreamSubagent` 多轮重审，且常驻 `SKIN_NOTES.md` 频繁变动击穿 7,600+ tokens 的 Prefix Cache。
   - 进一步审计发现，`USER.md` 在对话态仍存在**前景 `RememberTool` 与每轮后台 `PostprocessHook`（`postprocess.py`）两套独立写入器**：每轮对话后无条件额外拉起一次 `hook_llm` 工具循环整段覆写 `USER.md` section，既造成每轮多耗 1 次 LLM 调用，又存在后台旧快照覆盖前景新写入的竞态风险。
2. **商品鉴定（护肤柜调研）全链路四处断裂**：
   - 外部权威服务 `SkinVault`（`https://skinvault-test.onrunlab.com`，内置 `PaddleOCR + Bocha/Exa 联网检索 + Kimi K2.6`）在线可用，其唯一 HTTP 鉴品入口为 `POST /api/v2/cabinet/recognize`；
   - 但现有 Agent 侧：① `executors/skincare_cabinet.py` 将 `data:image/*;base64` 图片直接丢弃返回 `None`；② `ResearchSkincareProductTool` 在当前轮无图时盲调 `image_repo.get_latest(tenant_key)`，把用户的**历史人脸测肤自拍照**当商品包装图发给 `SkinVault` 导致返回 `unrecognized`；③ 纯文字报「品牌 + 商品名」时未接入 `SkinVault`，落入 0 条商品数据的本地空表 `__skinvault__` 100% 报错；④ HTTP 直连分支未清理远端临时草稿，也未触发 `SkincareCabinetCompletionCoordinator` 的承诺兑现与完成卡片唤醒。
3. **异步重任务 HTTP 直连与 Kafka 回调双轨重复实现**：
   - `executors/{deep_report,skin_diary,skincare_cabinet}.py` 与 `completions/{deep_research,skin_diary,skincare_cabinet}.py` 把“传输方式（HTTP vs Kafka）”和“完成态领域逻辑（落库、RAG 切块、Obligation 派发、用户唤醒）”耦合在两处重复编写。
4. **僵尸子智能体、LangGraph 残余与零调用死模块**：
   - 零调用的 `SkinDiarySubagent` / `DeepReportSubagent` / `SubagentStore`、`Mojing/runtime/completion/`（单数死包 6 文件，与生效的复数包 `completions/` 重名混淆）、`semantic_cache.py`、`memory_coalescer.py`、`memory/session.py`、空转 DB 仓储 `llm_cache_repo.py` 以及 `requirements.txt` 中的 `langgraph*` / `psycopg*` / `fastmcp` / `openpyxl` / `tos` / `rank-bm25` 零引用重依赖。
5. **Skill 手动卸载反模式与未通电伪 MCP 旁路**：
   - 手动 `unload_skill` 平白多耗 1 轮 LLM 往返；`Mojing/mcp/` 生产恒为 `None`。
6. **三套分词/BM25 各自为政**：
   - `product_resolver/bm25.py`（`rank-bm25`）、`rag/zh_tokenizer.py`（护肤词典分词）与 `storage/memory_repo.py`（自写 BM25）并存，专有成分词切分不一致。
7. **评测脚本泛滥与生产包内嵌重型离线 Judge**：
   - `Mojing/infra/eval_rubrics.py` 在生产热路径内嵌 450+ 行 LLM-as-a-Judge 与 Cohen's Kappa；`eval/archive/` 堆积 22 个过时/损坏脚本（9,897 行），顶层又并列 6 个重叠 `run_*.py` 入口。
8. **每轮后台 `ColdPath` LLM 猜谜与 Python 硬编码话术污染**：
   - `AnalyzeImageTool` 成功提交返回中硬编码了 `"肤况分析成功并同步后会自动生成今日护肤建议/肌肤日记"` 诱导主模型在纯发图（`content=""`）时乱许诺；随后每轮必跑的 `ColdPathHook`（`cold_path.py` + `obligation_extract`）调 `hook_llm` 根据助手单方面回复反向脑补出 `generate_skin_diary` 待办并自动触发肌肤日记。
   - `Mojing/tools/*.py` 与 `Mojing/context/providers.py` 散落大量硬编码对话指令与已删除死工具引导词（如 `notify_skin_diary_chat`、`肌肤日记助手`），`turn_orchestrator.py` 的 `chat` 闲聊车道硬编码人设且未注入 `USER.md`，同时文档混淆了「认知记忆三层」「缓存温度槽位 (`STABLE/WARM/HOT`)」与「异步任务串联回调 (`Obligation`)」。

## Decision

1. **正交厘清「认知记忆三层」与「缓存三槽位 (`STABLE / WARM / HOT`)」，下线 `DreamSubagent` 与 `PostprocessHook`**：
   - **认知记忆三层（按生命周期划分）**：
     1. **工作记忆（Working Memory）**：当前推理轮与最近 `10~20` 条对话滑窗（`loop.messages`）+ 本轮用户输入/图片 + 本轮工具调用结果。
     2. **情景记忆（Episodic Memory，`agent.agent_memory_entries`）**：滑窗超 20 条淘汰时由单步 `memory_extract` 经 `MemoryKeeper` 提炼归档（`state = 'active'`，`supersede` 旧冲突，支持 `expires_at`），每轮按查询混合召回 Top-K 注入 `WARM` 槽并支持 `retrieve_evidence` 深查。
     3. **长期语义记忆（Long-term Memory，`USER.md` + 业务主表 SSOT）**：`USER.md` 仅由三处确定性入口更新（前景 `RememberTool` 同步槽位写入、`skin_profile_sync` 更新 `## Learned Skin Profile`、`ingest_worker` 病历红线同步），`chat` / `standard` / `hard` 三车道统一挂载 `SOUL.md` 与 `USER.md`；业务资产真源归护肤柜 `backend.skincare_cabinet_products` 与个人报告库 `agent.personal_rag_chunks`。
   - **前缀缓存三槽位（按变化频率划分，非记忆类型）**：`STABLE`（全局静态系统规范与 6 常驻工具 Schema，唯一行为准则真源）-> `WARM`（用户级温热参考包：`USER.md`、护肤柜清单、召回情景记忆、时间/定位/天气缓存）-> `HOT`（实时工作记忆滑窗与简短客观状态标签）。
   - **彻底清洗 Python 硬编码话术污染**：工具成功返回（`message_focus` / `model_guidance`）只陈述客观执行事实，清除全部 `notify_skin_diary_chat` / `肌肤日记助手` 等死话术（仅门禁/失败分支保留安全兜底常量供 `verify_turn_factuality` 使用）；行为剧本唯一归口 `Mojing/workspace/*.md`。
2. **废除每轮 `ColdPathHook` LLM 猜谜，异步任务串联归位为确定性工具参数 (`after_complete`)**：
   - 物理下线 `Mojing/agent/background/cold_path.py`、`Mojing/workspace/cold_path.md`、`Mojing/runtime/executors/obligations.py`、`Mojing/runtime/post_turn.py`、`Mojing/runtime/turn_facts.py`、`Mojing/harness/hooks.py` 与 `obligation_extract` 队列工人，消除每轮对话后无条件多调 1 次 `hook_llm` 的算力抽税与脑补风险。
   - `AnalyzeImageTool` 新增可选参数 `after_complete: Literal["none", "skin_diary", "deep_report"] = "none"`，`DeepResearchTool` 新增可选参数 `after_complete: Literal["none", "skin_diary"] = "none"`；仅当用户本轮明确要求后续产物时由工具在入队时确定性写入 `agent.agent_obligations`（绑定本次 `task_id`），默认 `"none"` 绝不建待办；`mutate_skincare_cabinet(action="research_and_add")` 保持 Schema 不变并在异步模式下确定性绑定入柜回调。
3. **打通商品鉴定全链路（统一权威 `SkinVault` 引擎 + 本地 PG 单一事实源）**：
   - **防自拍串图**：`ResearchSkincareProductTool` 仅取本轮 `media` 或**当前会话近 15 分钟内 `latest_analysis_status = 'uploaded'`（未被 `analyze_image` 消费为测肤照）**的商品图，严禁跨会话或拿已测肤自拍照冒充商品图。
   - **有图与纯文字统一走 `POST /api/v2/cabinet/recognize`（180s 超时）**：支持 `https://` 预签名下载与 `data:image/*;base64` 直接解码上传；当无商品实拍图（纯文字 `brand + product_name`）且未启用 Kafka 时，在内存使用系统中文黑体渲染标准品名卡提交同一权威接口，100% 复用 `SkinVault` 的 `PaddleOCR + Bocha/Exa 联网检索 + Kimi K2.6` 成分与官图解析能力，显式拦截 `recognitionStatus == "unrecognized"`，绝不伪造或空壳入柜。
   - **单一事实源与远端草稿即焚**：完整落库本地 PG `backend.skincare_cabinet_products`（含 `commercial_img`、`specifications`、`core_ingredients`、`core_efficacy`、`risk_ingredients`）后，最佳努力调用 `DELETE /api/cabinet/products/{remote_id}` 清理 `SkinVault` 远端临时行。
4. **传输与完成态解耦（唯一 `CompletionCoordinator`）**：
   - 深度报告、肌肤日记、护肤柜调研无论通过 HTTP 直连返回还是 Kafka 状态事件返回，统一交由 `Mojing/runtime/completions/` 下的唯一 `CompletionCoordinator` 执行落库、RAG 切块、确定性回调派发与用户唤醒。
5. **纯粹化单主 Agent、原生工具链与唯一分词器**：
   - 下线僵尸子代理、`SubagentStore`、LangGraph 残留、`unload_skill` 手动卸载反模式、伪 MCP 包装层以及 `Mojing/runtime/completion/`（单数死包）、`semantic_cache.py`、`memory_coalescer.py`、`memory/session.py`、`llm_cache_repo.py`。
   - 全仓中文分词统一复用 `Mojing/rag/zh_tokenizer.py`，移除 `Mojing/product_resolver/` 与第三方零引用依赖。
6. **单一评测总控与生产观测解耦**：
   - 生产包 `Mojing/infra/` 仅保留 0-LLM 确定性回合指标与用户纠错回链；离线 LLM-as-a-Judge 与 Cohen's Kappa 归位至 `eval/rubrics.py`。
   - 清理 `eval/archive/` 与重复顶层 `run_*.py`，全仓唯一评测执行入口收敛为 `eval/run_convergence_eval.py`（支持 `--mode smoke|full` 与 `--module` 单模块定向运行）。

## Consequences

- **收益**：彻底消除 `DreamSubagent`、`PostprocessHook` 与 `ColdPathHook` 三重后台 LLM 抽税及脑补误触发；厘清「工作记忆 / 情景记忆 / 长期记忆」与「`STABLE / WARM / HOT` 缓存槽位」及「确定性任务回调」的唯一边界；清除全仓 Python 工具与上下文中的硬编码僵尸话术；有图/无图商品鉴定 100% 走通真实联网成分与官图解析；全仓模块唯一、提示词真源唯一、入口唯一、零僵尸依赖。
- **不变量边界**：`eval/golden/*.py` 冻结题库、`eval/reports/` 既有基线报告、`mojing-backend/migrations/` 已合并 SQL 迁移及主 Agent 常驻 6 核心工具、`remember`、`mutate_skincare_cabinet` 的 OpenAI JSON Schema 指纹保持 100% 不变。
