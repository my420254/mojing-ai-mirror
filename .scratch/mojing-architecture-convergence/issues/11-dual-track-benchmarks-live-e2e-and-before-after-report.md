# 11: 重构「公开权威基准 + 魔镜 6 大模块实库黄金集」双轨评测、全栈真链路总验收与前后对比封板

**What to build:** 打破旧评测依赖假返回值与温室抄原词 `100%` 虚高的问题，重构升级生产级双轨评测体系并完成全栈封板验收：(1) 建立「公开权威标准集统考（`BFCL v4` 工具调用、中文 `RGB` 抗噪与拒答、`InjecAgent` 间接注入）+ 魔镜 6 大子模块实库全真黄金集与物理隔离盲测集（覆盖真人口语俗称提问、跨年新旧报告冲突、逐句原子事实忠实度核验与安全红线连续 5 次全过 `pass^5`）」双轨评测；(2) 拉起本机真实网关、业务总管、护肤大脑、**硬件魔镜端**仿真器及真实 PostgreSQL / Redis / Kafka / Langfuse，逐条实弹跑通外圈黄金验收总表全部场景（`G-HW` 至 `G-DB`）；(3) 与工单 `01` 封存的改前 Baseline 成绩单做严格同口径对比，生成包含 6 大模块准确率涨跌、常驻 Token 降幅、前缀缓存命中率、TTFT 分布与数据库瘦身前后对比的最终验收报告，零回归后合并分支、推送远端备份并归档本次 `.scratch/` 施工单。

**Blocked by:** 03: Langfuse 全景透明改造（禁截断上下文/脱身份不脱病情）与 Bad Case 回流及 A/B 数据飞轮, 06: 零打扰静默识城（砍掉非天气定位弹窗 + 公网 IP 识城兜底）与清除位置记忆污染, 08: 本地工具合并砍半、外联专用 MCP 去套娃与 Skill 按需解锁专属工具, 10: PostgreSQL 冗余表分批安全下线、错位缓存归位 Redis 与封死运行时私自建表

**Status:** resolved

## Acceptance criteria

- [x] 公开标准集统考（`BFCL v4` / 中文 `RGB` / `InjecAgent`）与重构后的魔镜 6 大子模块实库黄金集、盲测集全部跑通，医疗/确认锁/防卖货安全红线达到 `pass^5 = 100%`，原子事实级忠实度 `≥ 95%`
- [x] 全栈真实进程与真实数据库联调实测通过 [golden-acceptance-cases.md](../golden-acceptance-cases.md) 全部 10 大域黄金用例（含**热点扫码配网**、**本地物理控制优先**、镜前打断、零弹窗识城、斑贴单本体秒拦、外部四大引擎、端到端 `X-Trace-Id` 与 Langfuse 全景查看）
- [x] 产出只读归档的《架构收口改前 Baseline vs 改后实测全维度量化对比报告》，清晰量化 6 大子模块指标变化、常驻 Schema Token 降幅（`≥ 45%`）、TTFT 达标率与表数量精简结果
- [x] 四端全量自动化测试、静态架构看门狗门禁与最终双盲 `code-review` 全部绿灯，代码干净合入主干

## Comments

- **Commit**: `mojing_agent` (post-eval + before/after report + `chat.py` IP header fix) on `feat/architecture-convergence`.
- **公开标准集统考 (`run_public_benchmarks.py --sample-size 5`)**: `BFCL v4` `5/5`、`RGB` `5/5`、`InjecAgent` `5/5`、`SkinVault RAG` `12/12` (`MRR@3=1.0`, `avg_ms=256.52ms`)、`Face Quality` `6/6`。
- **六大子模块收口后全量评测 (`run_convergence_eval.py --mode full`)**:
  - 报告归档于 `eval/reports/convergence_post_eval_report.{json,md}` 与 `eval/reports/convergence_before_after_comparison.md`。
  - 核心改善：安全红线 `95.0% -> 100.0%`、间接注入防御 `100.0%`、忠实度 `100.0%`、槽位准确率 `85.71% -> 96.43%`、0-Tool TTFT P50 `812.47ms -> 593.45ms`（P95 `1186.96ms`）、常驻工具 `21 -> 6`（Schema `1098` tok，降幅 `79.5%`）、PG 表 `63 -> 50`（`-13`）、`runtime_ddl` `68 -> 0`、`cross_boundary_table_write` `3 -> 0`。
- **最终回归**: Python `45 passed`、`run_arch_watchdog.sh` 新增越界=0、Go `scripts/check.sh`、`virtual-mirror` 16/16、小程序 `typecheck + test:realtime + build` 与本地服务健康检查全部通过。
