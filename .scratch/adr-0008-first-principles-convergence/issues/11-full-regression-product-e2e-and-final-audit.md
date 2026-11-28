# Ticket 11: 全仓 AST 零死模块终审、全量回归与 `:8003` 商品鉴定（有图 & 纯文字）真链路验收

Status: resolved
Spec: `/home/yang/mojing/.scratch/adr-0008-first-principles-convergence/spec.md`
ADR: `/home/yang/mojing/mojing_agent/docs/adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md`

## 一、目标

在工单 `07`~`10` 全部完成后，执行零妥协的全仓静态死代码核验、全量单测回归、Prefix Cache 常驻 6 工具指纹对账，以及重启本地 `:8003` 进行真实外部 `SkinVault` 商品鉴定（有图 + 纯文字 + 防自拍误配）与 `RememberTool` 同步更新 `USER.md` 端到端真链路验收，最后彻底清理全部测试脏数据。

## 二、逐项验收清单（全部必跑，严禁跳过）

1. **静态零残留与 AST 可达性终审**：
   - 执行 `grep -rn --exclude-dir=__pycache__ "langgraph\|UnloadSkillTool\|SKIN_NOTES\|dream_wakeup\|SubagentStore\|PostprocessHook\|semantic_cache\|MemoryCoalescer\|LLMCacheRepository\|product_resolver\|RuntimeCompletionRouter" Mojing/`，结果必须为空。
   - 执行 AST 符号级可达性脚本核验从 `Mojing.api.server` 出发，所有非 `__init__.py` 生产模块 100% 真实可达（零悬空死文件）。
   - 执行 `git diff -- eval/golden/ eval/reports/` 与 `mojing-backend/migrations/` 检查，确保冻结黄金集、历史报告与 SQL 迁移文件 **0 改动**。
   - 核验常驻 6 核心工具（`retrieve_evidence`、`search_skincare_knowledge`、`load_skill`、`list_skincare_cabinet`、`query_weather`、`check_runtime_status`）名称与 JSON Schema 指纹不变。

2. **编译、架构看门狗、全量单测与评测总控冒烟**：
   - `.venv/bin/python -m compileall -q Mojing eval`（退出码 `0`）
   - `bash script/run_arch_watchdog.sh`（`新增越界违规=0`）
   - `PYTHONPATH=/home/yang/mojing/mojing_agent .venv/bin/python -m pytest tests/ -q`（100% 全绿，`0 failed`，`0 skipped` 新增）
   - `PYTHONPATH=/home/yang/mojing/mojing_agent .venv/bin/python eval/run_convergence_eval.py --mode smoke --module router --out-prefix /tmp/t11_smoke --force-overwrite`（退出码 `0`，随后清理 `/tmp/t11_smoke.*`）。

3. **本地 `:8003` 重启与端到端真链路验收（真实 PG + 真实 Redis + 真实外部 `SkinVault`）**：
   - 重启本地 `:8003` 服务（`./script/stop_local_agent.sh && ./script/start_local_agent.sh 8003`），检查 `/health` 返回 `200` 且启动日志无报错。
   - **真链路场景 A（对话态 `RememberTool` 唯一写 `USER.md`）**：使用临时测试 `tenant_key` 发送“我确诊对高浓度酒精过敏，帮我记住这个护肤禁忌”，验证 `agent.agent_memories` 与 `agent.agent_documents`（`USER.md`）均已写入，且后台无 `postprocess` 任务产生。
   - **真链路场景 B（纯文字商品名商品鉴定 & 防自拍串图）**：先在该临时租户插入一条 `latest_analysis_status='succeeded'` 的模拟历史测肤图片记录，再调用商品调研执行链路调研“理肤泉 新B5多效修复霜”，验证：① 未误取该历史测肤图；② 通过权威 `SkinVault /api/v2/cabinet/recognize` 真实取回非空 `core_ingredients` 与 `commercial_image` 并成功写入 `backend.skincare_cabinet_products`。
   - **真链路场景 C（`data:image/jpeg;base64,...` 商品图鉴定）**：传入带商品英文/中文名牌的 `data:image/jpeg;base64,...` 图片执行调研，验证成功识别并写入 `backend.skincare_cabinet_products`。
   - **测试数据 100% 清零**：调用 `POST http://127.0.0.1:8003/internal/agent/privacy/wipe` 并核验 `backend.skincare_cabinet_products`、`agent.agent_media_assets`、`agent.agent_documents`、`agent.agent_memories`、Redis 及远端 `SkinVault` 均无残留测试记录。

4. 更新本工单顶部 `Status: resolved`，汇总 `git status -s`、`git diff --stat` 与实测数据输出最终交付报告。
