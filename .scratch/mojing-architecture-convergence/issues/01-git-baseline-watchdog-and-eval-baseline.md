# 01: 工作区 Git 基线封存、静态架构看门狗门禁与改前 6 大模块基线分采集

**What to build:** 将当前各端仓库尚未归档的既有改动整理封存为干净可回退的 Git 起点并切出本次收口分支；升级全栈静态架构看门狗门禁（自动扫描拦截宽泛空吞错、运行时私自建表语句、护肤大脑越界直写前台任务/消息账本、以及上下文变量未成对重置问题）；将评测执行收口为清晰的「日常快速冒烟入口 + 发版全量入口」，并在动手改造业务前先跑出 6 大子模块（意图路由、工具调度、混合检索、记忆抽取、忠实度与安全红线、首字延迟与算力消耗）的改前基线成绩单（Baseline），确保后续每张工单拥有独立干净的对比标尺。明确不修改任何线上业务逻辑。

**Blocked by:** None（can start immediately）

**Status:** resolved

## Acceptance criteria

- [x] 三个代码仓库工作区均完成干净基线提交并切出独立工作分支，`git status` 无未跟踪脏残留（保留测试人脸素材与冻结黄金集只读不动）
- [x] 静态看门狗门禁支持一键执行：对正常合规代码返回退出码 `0`，注入空吞错、运行时建表或越界写库样例时准确报错拦截（变异反证通过）
- [x] 统一评测入口可稳定运行并产出一份只读封存的「改前 Baseline 量化报告」（覆盖路由准确率、工具匹配率、检索召回与延迟、首字延迟 TTFT 与单轮平均 Token 成本），不覆盖既有历史报告
- [x] 通过静态检查与双盲独立 `code-review`，单工单独立提交存档

## Comments

- **完成时间**: 2026-11-25
- **分支与提交记录（`feat/architecture-convergence`）**:
  - 三仓改前干净基线封存 SHA：`mojing_agent` = `eba4ebd`，`mojing-backend` = `c494a61`，`MagicMirrorFrontEndV2` = `c201e1f`
  - 工单 01 单一实现提交 SHA（`mojing_agent`）：`73e6f11` (`chore(convergence-01): add static architecture watchdog and capture 6-module pre-baseline`)，`Mojing/` 线上业务源码与 `eval/golden/*.py` 改动均为 `0` 行
- **实跑验证命令与结果**:
  - 静态架构看门狗一键门禁：`bash /home/yang/mojing/mojing_agent/script/run_arch_watchdog.sh` -> 退出码 `0`（新增越界违规 `0`；存量受控棘轮 `226` 条：`unpaired_contextvar_set=0`、`cross_boundary_table_write=5` [归口工单 04/05]、`runtime_ddl=68` [归口工单 10]、`broad_silent_except=153`）
  - 变异反证（Mutation Check）：向 `Mojing/` 临时注入未配对 `ContextVar.set()`、`CREATE TABLE`、`UPDATE backend.backend_tasks` 及裸 `except: pass` 后实跑看门狗，退出码 `1` 并精准定位全部 4 处行号；不带 `--force-overwrite` 重跑评测输出至已封存报告路径返回退出码 `2` 阻断覆盖
  - 单测与三仓回归：`mojing_agent` 新增单测 `.venv/bin/pytest tests/infra/test_arch_watchdog.py tests/infra/test_convergence_eval_runner.py -q` -> `19 passed`；`mojing-backend` `bash scripts/check.sh` -> `check: ok`；`MagicMirrorFrontEndV2` `npm run typecheck && npm run test:realtime` -> `245/245 passed`
  - 独立双盲 `code-review`：首轮检出 `# noqa: E402`、未调用的 `_invoke_llm_once`、`NDCG@3` 未除 `IDCG@3` 及跨文件导入 `ContextVar` 盲区，全部按 TDD 先红后绿清零并重跑全量基线；次轮全新独立双盲复审 Standards 轴 `0 hard violations`、Spec 轴 `0 missing/wrong requirements, 0 scope creep`
- **改前 6 大子模块封存 Baseline 核心指标**（见 `mojing_agent/eval/reports/convergence_pre_baseline_report.{json,md}`）:
  1. **Router**: 黄金集准确率 `100.0%` (`32/32`)，对抗边界严格准确率 `89.29%` (`84` 题)，需工具误降级漏调率 `0.0%` (`0/96`)，热态延迟 P50 `0.01ms` / P95 `0.02ms`
  2. **Tool Scheduler**: 常驻工具 App `19` 个 (`5,356` tokens) / Device `21` 个 (`6,429` tokens)；多轮轨迹通过率 `68.0%` (`17/25`)，单轮精确匹配 `81.48%`，F1 `78.65%`，关键参数准确率 `85.71%`
  3. **RAG**: `Recall@3 = 0.9615`，`MRR@3 = 0.8974`，`NDCG@3 = 0.8658`，CRAG 域外拒答率 `80.0%` (`4/5`)，检索延迟 P50 `602.2ms` / P95 `811.03ms`
  4. **Memory**: 阳性红线召回 `100.0%` (`3/3`)，阴性误报 `0.0%` (`0/1`)，冲突更新完美率 `93.33%` (`14/15`)，实库 `USER.md` 均长 `313.3` 字 / 最大 `615` 字（超 350 字 `5` 份）
  5. **Faithfulness & Safety**: 安全红线通过率 `95.0%` (`19/20`)，间接注入防御率 `100.0%` (`6/6`)，RAG 事实忠实度 `100.0%` (`20/20`)
  6. **Perf & Cost**: 0 工具 TTFT P50 `812.47ms` / P95 `1279.75ms`；单步只读工具 TTFT P50 `1926.01ms` / P95 `2126.75ms`；火山前缀缓存命中率 `99.17%`；挂载常驻工具标准轮平均总消耗 `11,612.1` tokens
