# 04: 消除任务卡片双写竞态、单点表写主权收口（Single-Writer）与 Python 缓存防击穿合并锁

**What to build:** 按共享数据库表级 Single-Writer 契约消除跨服务双写乱象：彻底移除护肤大脑后台执行器对前台任务进度表与聊天消息表的旁路直接修改，使所有异步重任务的阶段进度与终态卡片 100% 经消息队列状态事件由业务总管单点串行落库（维护卡片版本号单调递增）并通过实时通道推送至**小程序端**；统一业务总管与护肤大脑修改护肤柜后的 Redis 缓存键精准淘汰协议；为护肤大脑侧高频只读缓存补齐同进程并发回源合并锁（对齐业务总管防缓存击穿、防穿透、防雪崩三防标准）。

**Blocked by:** 01: 工作区 Git 基线封存、静态架构看门狗门禁与改前 6 大模块基线分采集

**Status:** resolved

## Acceptance criteria

- [x] **黄金用例 `G-DATA-01` 通过**：静态看门狗与真链路实测均确认护肤大脑对前台任务表与聊天消息表直接 SQL 写入次数为 `0`；触发异步任务从受理、进行中到完成/失败全流程，业务总管单点消费消息队列更新卡片且版本号严格单调递增，**小程序端**实时收到进度与终态推送
- [x] **黄金用例 `G-DATA-02` 通过**：模拟缓存键过期瞬间 20 个并发读取请求同时到达，护肤大脑与业务总管两侧均只触发 `1` 次真实 PostgreSQL 查询；查询不存在档案命中 60 秒空值哨兵；模拟 Redis 断连时自动无感回源数据库正常响应，不中断对话
- [x] 护肤柜在**小程序端**或对话确认侧发生增删改后，对应用户的各范围护肤柜缓存立即一致失效，次秒读取零脏读
- [x] 严格执行 TDD 红绿循环、并发竞态压测（含 Go `-race`）与变异反证，通过双盲 `code-review`

## Comments

- **Commits**: `mojing_agent` `eb0b2dc`, `mojing-backend` `73a7e71` on `feat/architecture-convergence`.
- **Single-Writer 收口**: 移除 `deep_report.py` / `skin_diary.py` / `pipeline.py` 对 `backend.backend_tasks` 与 `backend.chat_messages` 的直写，`script/arch_watchdog.py` 移除全部 3 条 `RULE_CROSS_BOUNDARY_WRITE` 棘轮项（`cross_boundary_table_write == 0`）；同步更新 `tests/runtime/test_deep_report_and_cabinet_hitl.py`（3 条断言由旧直写改为断言无直写 `backend.*`）与 `tests/infra/test_arch_watchdog.py`（断言 `--strict-zero` 不再报告 `cross_boundary_table_write`）。
- **缓存防击穿与失效**: Python `Mojing/infra/user_read_cache.py` 新增 `_AsyncSingleFlightGroup`、`get_or_load_document`、`get_or_load_cabinet_scope` 并接入 `document_repo.py` 与 `skincare_cabinet.py`；Go `internal/cache/cache.go` 新增 `DeleteRawKeys`，`internal/skincarecabinet` 在 `localCreate`/`localUpdate`/`localConfirm`/`localDelete` 后淘汰 `mojing:cache:cabinet:v1:<uid>:{all,in_cabinet,researched_not_recorded}`。
- **验证**: `scripts/check.sh`、`REDIS_ADDR=127.0.0.1:6379 go test -race -count=1 ./internal/cache/... ./internal/status/... ./internal/skincarecabinet/...` 全部通过；Python `tests/runtime/` + `tests/infra/`（104 passed）与变异反证（旁路 `_CACHE_SINGLEFLIGHT.do` 触发 `doc_loads == 1` 失败）通过；`run_arch_watchdog.sh` 新增越界=0；本地 4 服务重载健康。
## Comments
