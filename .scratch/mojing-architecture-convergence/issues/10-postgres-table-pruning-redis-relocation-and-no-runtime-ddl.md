# 10: PostgreSQL 冗余表分批安全下线、错位缓存归位 Redis 与封死运行时私自建表

**What to build:** 对全库 61 张 PostgreSQL 表执行安全彻底的 Expand–Contract 大扫除：(1) 将大模型静态前缀缓存与每日动作计数彻底迁回带自动过期的 Redis，将任务调用重试状态并入任务主表字段，将用户阶段状态并入**个人安全本体**/画像，并将媒体图片资产统一归口业务总管媒体表；(2) 移除护肤大脑对 2 张“只写不读”黑洞表的无意义写入代码，拔除遗留图检查点模块，并彻底删除护肤大脑启动或运行期全部私自 `CREATE TABLE / CREATE INDEX` 语句，使全库 DDL `100%` 唯一归口业务总管迁移工具管理；(3) 在业务总管迁移目录向前追加标准清理迁移（绝不篡改已合入历史迁移），安全下线 6 张死表与废弃图检查点表、2 张黑洞表及 5+ 张过度设计碎表/错位缓存表。

**Blocked by:** 04: 消除任务卡片双写竞态、单点表写主权收口（Single-Writer）与 Python 缓存防击穿合并锁, 05: 清退本地报告与看图识品旁路、修复化妆品成分调研空壳坑、清净公共百科脏数据与统一五维肤质评估, 09: 100% 后台预编译「个人安全本体 + 个人皮肤百科」三层记忆闭环与高风险单次温和补问

**Status:** resolved

## Acceptance criteria

- [x] **黄金用例 `G-DB-01` 通过**：在全新空库从头执行全量迁移与在现有实库执行增量升级均双向零报错；13+ 张死表、废弃检查点表、只写不读黑洞表与错位缓存表确认已从数据库移除，既有有效用户、护肤柜、报告、日记与档案数据零丢失
- [x] 静态看门狗门禁扫描全仓确认：护肤大脑业务源码中 `CREATE TABLE` 出现次数严格为 `0`，对已下线表的引用次数严格为 `0`
- [x] 大模型前缀缓存与每日配额计数在 Redis 中读写及到期重置正常，启动业务总管与护肤大脑全套服务无任何缺表异常
- [x] 跑通双端全量单元/集成/契约测试（含 Go `-race`）与变异反证，通过双盲 `code-review`

## Comments

- **Commits**: `mojing-backend` `6e9e620` (migration `000004`), `mojing_agent` `7c37109` on `feat/architecture-convergence`.
- **PG 瘦身与迁移收口**: 新增 `000004_prune_dead_tables.up.sql` 安全下线 `public.{checkpoints,checkpoint_blobs,checkpoint_writes,checkpoint_migrations}` 及 `agent.{skin_diary_outbox,agent_document_versions,agent_runtime_task_events,agent_llm_prefix_caches,agent_action_usage,agent_subagent_artifacts,agent_document_block_meta,agent_user_state,schema_migrations}` 共 13 张表（全库由 63 张降至 50 张）；空库从头迁移 `000001..000004` 与实库增量升级均 `version: 4 dirty: false`。
- **Redis 归位与零运行时 DDL**: `LLMCacheRepository`、`ActionUsageRepository`、`TenantStateRepository` 迁至 Redis 并接入 `infrastructure.py`；清除 `daily_quota_ledger.py`/`personal_rag_store.py`/`document_block_meta_repo.py`/`postgres_database.py` 全部 68 条 `runtime_ddl` 并移除 `script/arch_watchdog.py` 全部 `RULE_RUNTIME_DDL` 棘轮豁免（`runtime_ddl == 0`）；同步更新 `tests/infra/test_arch_watchdog.py` 断言 `--strict-zero` 不再报 `runtime_ddl`。
- **验证**: `test_convergence_10_db_pruning_and_redis.py`（2 passed）+ 变异反证、`test_arch_watchdog.py`（10 passed）、`run_arch_watchdog.sh`（0 新增违规）、Go `scripts/check.sh` 全部通过；本地 4 服务栈重载全部健康（`agent:8003` pid=373777）。
