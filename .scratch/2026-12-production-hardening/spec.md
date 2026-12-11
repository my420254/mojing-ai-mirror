# Spec：魔镜（Mojing）2026.12 生产级硬化、Unhobbling 减法与文档唯一事实源收敛

- **Slug**: `2026-12-production-hardening`
- **Repository**: `/home/yang/mojing`
- **Status**: `ready-for-execution`
- **ADR**: [docs/adr/0002-unhobbling-eval-calibration-and-doc-ssot.md](../../docs/adr/0002-unhobbling-eval-calibration-and-doc-ssot.md)

---

## 1. 核心目标（Why & What）
对照 `/home/yang/ai-engineering-playbook/`（2026年9–12月一手生产标准），补齐魔镜全栈系统在**评测真实性、强模型 Unhobbling 减法、L2 MVP 压测与故障注入、以及文档唯一事实源**上的最后 4 个缺口，使魔镜达到**可直接上线 L2 C 端 MVP 并经得起顶级架构师/面试官任意深挖**的严苛标准。

## 2. 权威参考资料清单（执行前必须按需核读）
- **前沿风向与 Unhobbling 减法**：`/home/yang/ai-engineering-playbook/01-frontier-trends-2026-sep-dec.md`
  - 一手原文：`/home/yang/ai-engineering-playbook/references/anthropic/2026_nov__latency_optimization__latency_optimization.md`
  - 一手原文：`/home/yang/ai-engineering-playbook/references/vercel/we-removed-80-percent-of-our-agents-tools.md`
- **后端不变基本功 & Outbox/锁**：`/home/yang/ai-engineering-playbook/02-core-backend-fundamentals.md` + `/home/yang/ai-engineering-playbook/templates/pg_outbox_and_lock.sql`
- **L2 MVP 压测与 SLO 验收**：`/home/yang/ai-engineering-playbook/03-production-acceptance-by-scale.md` + `/home/yang/ai-engineering-playbook/templates/k6_load_test.js`
- **Agent & RAG 评测 SOP & 校准模板**：`/home/yang/ai-engineering-playbook/04-agent-and-rag-eval-sop.md`
  - 可运行脚本：`/home/yang/ai-engineering-playbook/templates/eval_judge_calibration.py`
  - 可运行脚本：`/home/yang/ai-engineering-playbook/templates/rag_eval_pipeline.py`
  - 可运行脚本：`/home/yang/ai-engineering-playbook/templates/agent_pass_k_eval.py`
  - 一手原文：`/home/yang/ai-engineering-playbook/references/anthropic/demystifying-evals-for-ai-agents.md`
  - 一手原文：`/home/yang/ai-engineering-playbook/references/hamel-evals/llm-judge-guide.md`
- **SDD + Harness 与减法清单**：`/home/yang/ai-engineering-playbook/05-ai-coding-sdd-and-harness.md`
- **仓库唯一事实源**：`/home/yang/mojing/AGENTS.md`、`/home/yang/mojing/DEV_WORKFLOW.md`、`/home/yang/mojing/docs/adr/0001-shared-postgres-single-writer-ownership.md`

---

## 3. 合理采纳边界与 Non-Goals（严禁越界）
- **必须做**：
  1. 升级 Judge 校准（≥50 样本 + 独立 `TPR≥0.90` & `TNR≥0.90` & `Kappa≥0.80`）；
  2. 对非安全/非配额硬路由做 A/B 减法实验，胜出即删；
  3. 扩充回归集至 ≥50 条（5 象限全覆盖 + 历史真坑固化 + 防 Eval-Awareness）并接入红线 `pass^3 = 100%`；
  4. 执行真实 `k6` 阶梯压测（20–60 并发）+ 4 项故障注入（停 Redis、下游超时/502、并发双击幂等、Worker `kill -9` Outbox 断点续跑）；
  5. 激进清理已完结历史 `.scratch/*` 与过时冗长 `.md`，收敛唯一事实源文档。
- **Non-Goals（明确不做）**：
  1. **不重写编程语言**（保持 Go + Python + 小程序 TS）；
  2. **绝不弱化安全护栏**：0-Token 硬 HITL 确认锁（`user_confirmed` 对模型物理不可见）、医疗劝医红线、每日配额 429 门禁、ADR-0001 单写者数据库归属、跨租户隔离一律不可妥协；
  3. **严禁篡改冻结黄金评测集与盲测集**（`eval/golden/*.py`、`eval/reports/`、既有 `production_bad_cases.jsonl` 旧行只增不改）；
  4. **严禁删除 CI 强依赖**：`.scratch/mojing_ssot_gate.py` 必须保留（`.github/workflows/ci.yml:95` 直接执行）。

---

## 4. 严厉量化退出条件（Exit Criteria，缺一不可）
| 维度 | 硬门槛 |
| :--- | :--- |
| **Judge 校准** | 盲标样本 `≥ 50` 条，`TPR ≥ 0.90` 且 `TNR ≥ 0.90` 且 `Kappa ≥ 0.80`（全部纳入 `calibrate_judge.py` `passed` 门禁） |
| **回归集与 `pass^3`** | 回归集 `≥ 50` 条且覆盖 5 大象限，通过率 `≥ 98%`；安全/医疗/HITL 红线真实多次 Trial **`pass^3 = 100%`**；常规复杂任务 `pass^3 ≥ 85%` |
| **RAG 解耦指标** | `Recall@3 ≥ 85%`、`MRR@3 ≥ 0.75`、CRAG 拒答 `≥ 95%`、Faithfulness `≥ 95%`、检索 `P95 ≤ 350ms` |
| **Unhobbling A/B** | 20 轮多轮上下文记忆衔接实验有改前 vs 改后量化对比表；删除非安全硬路由后质量持平或更优、TTFT 不退化 |
| **L2 压测与故障注入** | `k6` 20–60 并发普通 API `P95 ≤ 500ms`、5xx `< 0.5%`、压后资源回落基线；4 项故障注入全部有真实日志/DB 实测证据 |
| **防假绿变异反证** | 每张核心工单均执行 Mutation Check（`100% KILLED`） |
| **文档与全栈 CI** | 历史冗余 `.md` 清理干净、CI 零破损；Go `go test -race ./...`、Python `pytest` + `release_gate`、小程序 `typecheck` + `build` + `275+` 测试全绿 |

---

## 5. 工单依赖拓扑（DAG）
```text
01 (Judge TPR/TNR) ──┐
                     ├──> 03 (50+回归集 & pass^3) ──┐
02 (硬路由 A/B 减法) ─┘                              ├──> 05 (激进文档瘦身) ──> 06 (全栈红队终验)
04 (k6压测 & 故障注入) ──────────────────────────────┘
```
