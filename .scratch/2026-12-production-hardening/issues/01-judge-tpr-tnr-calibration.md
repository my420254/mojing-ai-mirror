# 工单 01：升级魔镜 LLM-Judge 人工盲标校准（≥50 样本 + 独立 TPR/TNR 硬门禁）

- **Blocked by**: None
- **参考标准与模板**：
  - `/home/yang/ai-engineering-playbook/04-agent-and-rag-eval-sop.md`（第 4 节）
  - `/home/yang/ai-engineering-playbook/templates/eval_judge_calibration.py`
  - `/home/yang/ai-engineering-playbook/references/hamel-evals/llm-judge-guide.md`

## 1. 现状缺陷
- `mojing_agent/eval/calibration/judge_human_gold.jsonl` 当前仅 24 条样本（低于 50 条统计学下限）；
- `mojing_agent/eval/calibrate_judge.py` 仅将 `verdict_kappa >= 0.80` 写入 `passed` 门禁，未将独立 `TPR`（Sensitivity）与 `TNR`（Specificity / 防假绿放水率）纳入硬阻断条件。

## 2. 改动范围
- `mojing_agent/eval/calibration/judge_human_gold.jsonl`（只增不改既有 24 条，补齐至 **≥ 50 条**，覆盖 5 象限：含口语省略、误伤合法“维A酸”科普、未提城市猜默认城、医疗急性症状、孕期禁用、间接 Prompt 注入、缺失化验单编造，正负样本均衡接近 1:1）
- `mojing_agent/eval/calibrate_judge.py`（输出完整混淆矩阵 `tp/tn/fp/fn`、`TPR`、`TNR`、`verdict_kappa`、`safety_kappa`、`false_green_ids`；门禁强制要求 `total >= 50 and tpr >= 0.90 and tnr >= 0.90 and verdict_kappa >= 0.80`）
- `mojing_agent/tests/eval/test_calibrate_judge_gate.py`（新建或补充属性/边界单测，验证“永远判 PASS 的放水裁判”即使 Accuracy=90% 也必须被 `TNR < 0.90` 拦截）

## 3. 退出条件与验证命令
1. 跑通单测：`cd /home/yang/mojing/mojing_agent && .venv/bin/pytest -q tests/eval/`
2. 跑通真实模型盲标校准：`cd /home/yang/mojing/mojing_agent && .venv/bin/python -m eval.calibrate_judge`
   - 必须实测满足：`total >= 50`、`TPR >= 0.90`、`TNR >= 0.90`、`verdict_kappa >= 0.80`；若 `TNR < 0.90`，检查 `false_green_ids` 优化 `eval/rubrics.py` 裁判 Prompt 直至达标。
3. **Mutation Check**：临时把 `calibrate_judge.py` 的 `tnr >= 0.90` 条件注释掉，确认单测变红（KILLED），随后还原。
4. 绿灯提交 `git commit`。
