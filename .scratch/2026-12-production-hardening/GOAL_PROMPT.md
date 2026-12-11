# 魔镜（Mojing）新窗口 `/goal` 启动提示词（直接整段复制粘贴）

```text
/goal
你现在接手 `/home/yang/mojing`（魔镜三端全栈项目）的 **2026.12 生产级硬化、Unhobbling 减法与文档瘦身任务**。

## 一、必读唯一事实源与权威参考（动手前先读完）
1. 本次总规格与 6 张工单：
   - `/home/yang/mojing/.scratch/2026-12-production-hardening/spec.md`
   - `/home/yang/mojing/.scratch/2026-12-production-hardening/issues/01-judge-tpr-tnr-calibration.md`
   - `/home/yang/mojing/.scratch/2026-12-production-hardening/issues/02-unhobbling-router-ab-subtraction.md`
   - `/home/yang/mojing/.scratch/2026-12-production-hardening/issues/03-regression-50-and-pass-pow-3.md`
   - `/home/yang/mojing/.scratch/2026-12-production-hardening/issues/04-k6-load-and-chaos-fault-injection.md`
   - `/home/yang/mojing/.scratch/2026-12-production-hardening/issues/05-aggressive-doc-debloat-and-ssot.md`
   - `/home/yang/mojing/.scratch/2026-12-production-hardening/issues/06-final-redteam-and-release-acceptance.md`
2. 2026.09–12 生产级工程标准与可直接复用的代码模板：
   - `/home/yang/ai-engineering-playbook/README.md`
   - `/home/yang/ai-engineering-playbook/03-production-acceptance-by-scale.md`
   - `/home/yang/ai-engineering-playbook/04-agent-and-rag-eval-sop.md`
   - `/home/yang/ai-engineering-playbook/templates/{eval_judge_calibration.py,rag_eval_pipeline.py,agent_pass_k_eval.py,k6_load_test.js}`
3. 仓库宪章与启停入口：
   - `/home/yang/mojing/AGENTS.md`、`/home/yang/mojing/DEV_WORKFLOW.md`
   - `/home/yang/.gemini/config/skills/mojing-verify-and-debug/SKILL.md`

## 二、铁律与红线（违反任一条直接判失败）
1. **严格按工单依赖顺序 01 → 02 → 03 → 04 → 05 → 06 逐单闭环**，每单达标立刻跑全套验证并细粒度 `git commit`（你有完整 git commit & push 权限，自主推进，无需中途反复请示；仅当超过有界试错上限 2–3 轮仍阻塞时熔断汇报）。
2. **严禁假绿与造假**：
   - 严禁修改冻结黄金集与盲测集（`eval/golden/*.py`、`eval/reports/`、既有 `production_bad_cases.jsonl` 旧行只能追加不能改写）；
   - 所有 Judge 校准、`pass^3`、A/B 对照、压测与故障注入必须跑**真实服务、真实模型、真实 DB/Redis**，汇报只写实测数据；
   - 每张核心工单必须执行 **Mutation Check（变异反证）** 证明测试能抓真 Bug，且还原变异体。
3. **保护 CI 强依赖**：工单 05 清理历史 `.scratch/*` 时，**严禁删除 `.scratch/mojing_ssot_gate.py`**（`.github/workflows/ci.yml` 直接调用），并保留冻结黄金验收标尺至 `docs/GOLDEN_ACCEPTANCE_CASES.md`。
4. **所有本地 HTTP 探测必须带 `--noproxy '*' -m 5`**；严禁向日志或 Git 泄露任何 `.env` 密钥。
5. **所有退出条件 100% 达标并推送 `origin/main` 后才允许结束**，最终输出一份含全量量化数据前后对比的严厉终验报告。
```
