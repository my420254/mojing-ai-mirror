# 工单 05：魔镜文档激进大瘦身与唯一事实源（SSOT）收敛

- **Blocked by**: `01`, `02`, `03`, `04`
- **参考标准**：`/home/yang/ai-engineering-playbook/05-ai-coding-sdd-and-harness.md`（Code Health 降本 22%–35%）

## 1. 现状缺陷
- `.scratch/` 下堆积 6 个已完结的历史冲刺目录（`adr-0008/0009/0010`、`mojing-architecture-convergence`、`mojing-bigtech-hardening`、`mojing-route2-debloat`）；
- `docs/魔镜AI全栈架构与面试实战深度指南.md` 等长文包含大量已过时或与现代码矛盾的信息，持续污染 AI 上下文。

## 2. 改动范围（严格遵守保护清单！）
- **保护项（严禁删除！）**：
  1. `.scratch/mojing_ssot_gate.py`（`.github/workflows/ci.yml:95` 强依赖）；
  2. 将 `.scratch/mojing-architecture-convergence/golden-acceptance-cases.md` 迁移保留为 `docs/GOLDEN_ACCEPTANCE_CASES.md`（冻结外圈标尺）；
  3. 保留 `docs/adr/` 下全部 ADR（含 `0001` 与 `0002`）。
- **激进清理项**：
  1. 删除上述 6 个已完结的历史 `.scratch/*` 目录（清理前 `grep -rn` 确认无 CI/测试硬编码引用，若有引用先迁移指向新路径）；
  2. 删除过时冗长的 `docs/魔镜AI全栈架构与面试实战深度指南.md`；
  3. 核查并更新 `README.md`、`AGENTS.md`、`DEV_WORKFLOW.md`、`GLOSSARY-MAP.md`、`mojing_agent/AGENTS.md`、`mojing_agent/GLOSSARY.md`、`mojing-backend/README.md`、`MagicMirrorFrontEndV2/README.md`，删除与当前代码矛盾的过时描述（如已删除的旧模块、旧路由、旧工具数），确保每个文档精炼且 100% 反映真实代码。

## 3. 退出条件与验证命令
1. `cd /home/yang/mojing/mojing_agent && .venv/bin/python ../.scratch/mojing_ssot_gate.py` 执行通过（验证 CI 门禁零破损）；
2. 扫描全仓 `.github/workflows/` 与 `tests/`，确认无任何指向已删 `.md` 或 `.scratch/` 的悬空引用；
3. 绿灯提交 `git commit`。
