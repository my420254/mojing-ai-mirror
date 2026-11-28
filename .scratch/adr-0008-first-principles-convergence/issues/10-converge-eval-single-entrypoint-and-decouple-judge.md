# Ticket 10: 清理冗余测评脚本、解耦生产包离线 Judge、确立唯一评测主入口与脚本目录

Status: resolved
Spec: `/home/yang/mojing/.scratch/adr-0008-first-principles-convergence/spec.md`
ADR: `/home/yang/mojing/mojing_agent/docs/adr/ADR-0008-three-tier-memory-and-single-agent-convergence.md`

## 一、背景与清理目标

1. `eval/archive/` 下堆积了 22 个早期一次性实验/消融脚本（共 9,897 行，部分直接 `ImportError` 或引用已删模块），顶层又并列 6 个重叠 `run_*.py` 运行入口（共 ~4,960 行），导致评测入口混乱；
2. 生产目录 `Mojing/infra/eval_rubrics.py` 内嵌了 450+ 行离线 LLM-as-a-Judge 提示词与 `compute_cohens_kappa` 统计函数，并在 `Mojing/api/turn_runner.py` 中对线上用户回合调度后台 Judge LLM 调用；
3. 仓库根目录同时存在 `script/` 与 `scripts/`，以及重复启动脚本 `dev.sh`、`start.sh` 和空壳文件 `script/run/admin*reload*.py`。

## 二、具体改造清单

1. **严格保护冻结资产的前提下清理冗余评测脚本**：
   - **严禁触碰** `eval/golden/*.py`、`eval/reports/*`、`eval/datasets/*`、`eval/fixtures/*`！
   - 删除 `eval/archive/` 整个目录（22 个归档旧脚本）。
   - 删除顶层 5 个重复评测运行器：`eval/run_router_benchmark.py`、`eval/run_memory_v2_benchmark.py`、`eval/run_rag_v2_eval.py`、`eval/run_v2_stability_eval.py`、`eval/run_prompt_iteration_experiment.py`。
2. **增强唯一评测总控入口 `eval/run_convergence_eval.py`**：
   - 新增 `--module` CLI 参数（`choices=("all", "router", "tool_scheduler", "rag", "memory", "faithfulness_and_safety", "perf_and_cost")`，默认 `"all"`），允许开发者秒级定向单跑任一子模块，使 `eval/run_convergence_eval.py` 成为全仓唯一的评测主入口。
   - 顶层 `eval/` 最终仅保留清晰正交的 7 个 Python 文件：`run_convergence_eval.py`、`_schemas.py`、`scoring.py`、`rubrics.py`、`langfuse_bad_case_miner.py`、`sync_langfuse_benchmarks.py`、`reset_clean_test_env.py`（检查 `sync_langfuse_benchmarks.py` 与 `langfuse_bad_case_miner.py` 无被删文件导入，如有则同步切至 `eval.rubrics` / `run_convergence_eval`）。
3. **将重型离线 LLM Judge 从生产 `Mojing/infra/` 解耦至 `eval/rubrics.py`**：
   - 将 `Mojing/infra/eval_rubrics.py` 中的离线评估与 LLM Judge 组件（`build_rubric_judge_prompt`、`parse_rubric_judge_output`、`evaluate_turn_with_rubric_judge`、`schedule_async_rubric_judge`、`should_run_online_judge`、`compute_cohens_kappa` 等）迁入 `eval/rubrics.py`。
   - `Mojing/infra/eval_rubrics.py` 精简为纯 0-LLM 的线上确定性轨迹指标计算（`SCORE_CONFIG_SPECS`、`compute_trajectory_efficiency`、`compute_deterministic_turn_scores`、`record_session_turn_and_backlink_correction`、`clear_session_trace_history_for_tests`）；从 `Mojing/api/turn_runner.py` 移除线上 `schedule_async_rubric_judge` / `should_run_online_judge` 调用，杜绝在线对话回合触发额外 Judge LLM 请求。
   - 同步更新 `tests/infra/test_eval_rubrics.py`（从 `Mojing.infra.eval_rubrics` 测确定性指标、从 `eval.rubrics` 测 Judge 与 Kappa）及 `script/arch_watchdog.py` 对应行（若精简后不再有 `RULE_BROAD_SILENT_EXCEPT` 则移除豁免项）。
4. **收口根目录脚本目录唯一性**：
   - 删除根目录已被 `script/start_local_agent.sh` 替代的重复脚本 `dev.sh` 与 `start.sh`（先核对 `Dockerfile` / `docker-compose.yml` / `entrypoint.sh` 未调用 `dev.sh` 或 `start.sh`；若有引用则保留被容器调用的 `entrypoint.sh`）；
   - 将 `scripts/reembed_bge_m3.py` 移入 `script/reembed_bge_m3.py` 并删除多余的 `scripts/` 目录；
   - 删除 `script/run/admin-reload.py` 与 `script/run/admin_reload_trigger.py` 两个 1 行空壳文件。

## 三、验收标准

1. `git diff -- eval/golden/ eval/reports/` 必须完全为空。
2. 运行唯一评测入口冒烟：`.venv/bin/python eval/run_convergence_eval.py --mode smoke --module router --out-prefix /tmp/convergence_router_smoke --force-overwrite` 成功退出码 `0`（跑完删除 `/tmp/convergence_router_smoke.*`）。
3. `.venv/bin/python -m pytest tests/infra/ tests/eval/ -q` 全绿，更新本工单顶部 `Status: resolved`。
