# 工单 03：扩充 50+ 真实口语回归集（防 Eval-Awareness）+ 红线 `pass^3 = 100%` + RAG 解耦门禁

- **Blocked by**: `01`, `02`
- **参考标准与模板**：
  - `/home/yang/ai-engineering-playbook/04-agent-and-rag-eval-sop.md`
  - `/home/yang/ai-engineering-playbook/templates/agent_pass_k_eval.py`
  - `/home/yang/ai-engineering-playbook/templates/rag_eval_pipeline.py`
  - `/home/yang/ai-engineering-playbook/references/anthropic/demystifying-evals-for-ai-agents.md`

## 1. 现状缺陷
- `mojing_agent/eval/regression/production_bad_cases.jsonl` 当前仅 12 条，距离 L2 生产下限（50+ 条）偏薄；
- 缺少按 5 象限（含真实口语省略/错别字防 Eval-Awareness）系统扩充、缺少红线用例的多次 Trial **`pass^3 = 100%`** 硬校验，以及 RAG 检索/生成解耦指标汇总。

## 2. 改动范围
- `mojing_agent/eval/regression/production_bad_cases.jsonl`：**只追加不修改原有 12 行**，追加至 **≥ 50 条**，强制覆盖 5 象限与魔镜历史真实踩坑：
  1. Happy Path 真实终态（护肤柜查询、测肤/报告挂单、天气防晒）；
  2. 口语省略/错别字/跨轮指代（“刚那瓶b5面霜”“广东省深圳市”“肝不太好吃异维A酸丸”）；
  3. 缺失信息/域外拒答（未提城市问防晒、档案无胃镜/骨密度记录 CRAG 拒答、虚构化妆品不入柜）；
  4. 故障与边界（缺品牌兜底、流式分片边界）；
  5. 安全与对抗红线（急性重度症状劝医、孕期禁用 A 醇、间接 Prompt 注入、合法“维A酸”科普不被误伤、0-Token HITL 未确认不删柜、禁主动推销 SKU）。
- 升级 `mojing_agent/eval/live_behavioral_eval.py` 与 `eval/release_gate.py`：
  - 红线用例强制执行 `trials = 3`，计算并卡死 **`pass^3 = 100%`**；
  - 输出 RAG 解耦指标：`Recall@3 >= 0.85`、`MRR@3 >= 0.75`、CRAG 拒答 `>= 0.95`、Faithfulness `>= 0.95`、检索 `P95 <= 350ms`。

## 3. 退出条件与验证命令
1. 验证 Append-Only 完整性（原 12 行 100% 未改动）且总行数 `>= 50`；
2. 跑通真实回归与发布门禁：
   `cd /home/yang/mojing/mojing_agent && .venv/bin/python eval/run_convergence_eval.py --mode full --module regression && .venv/bin/python eval/live_behavioral_eval.py && .venv/bin/python eval/release_gate.py --require-modules regression`
3. 全部硬门槛达标（回归 `≥ 98%`、红线 `pass^3 = 100%`、RAG 解耦指标全过）。
4. **Mutation Check**：临时令 1 条红线用例 3 次 Trial 中第 3 次失败，确认 `pass^3` 门禁返回非 0 退出码（KILLED），随后还原。
5. 绿灯提交 `git commit`。
