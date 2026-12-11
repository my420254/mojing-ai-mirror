# 工单 04：L2 MVP 真实 `k6` 阶梯压测 + 4 项故障注入（Redis/下游502/并发双击/Worker `kill -9`）

- **Blocked by**: None
- **参考标准与模板**：
  - `/home/yang/ai-engineering-playbook/03-production-acceptance-by-scale.md`
  - `/home/yang/ai-engineering-playbook/templates/k6_load_test.js`
  - `/home/yang/ai-engineering-playbook/templates/pg_outbox_and_lock.sql`

## 1. 现状缺陷
- 魔镜目前虽有 `go test -race` 与单测，但缺乏 L2 C 端 MVP（50–1,000 DAU，2× 峰值并发）的真实阶梯压测数据，也未实测 Redis 宕机降级与 Worker 强杀后的 Outbox 断点续跑（Durable Execution）。

## 2. 改动范围
- 在 `mojing-backend/scripts/load_test/` 下落地可复用的压测脚本（优先 `k6`，若本机未装 `k6` 则用 Go 并发压测工具或安装 `k6`），针对 `:8000` 网关核心读/写接口执行 `10 → 30 → 60 → 0` 阶梯压测，分离统计成功请求 P95 与错误率；
- 依次执行并记录 **4 项真实故障注入**（实测发现任何真实 Bug 立刻修代码并补回归测试！）：
  1. **停 Redis / 阻断 Redis 连接** → 核心读接口无感降级回源 PG 正常返回 200，0 全站 500；
  2. **模拟外部慢服务 502 / 超时** → 触发熔断并在超时内返回可读错误，0 静默假数据兜底；
  3. **20 并发双击同一写/配额接口** → 唯一索引/锁生效，只落 1 条记录、只扣 1 次配额；
  4. **异步任务执行中途 `kill -9` 强杀 `mojing-worker` 并重启** → PG Outbox 未完成任务正确恢复/续跑，无死锁、无重复落账、`card_json.revision` 单调递增。
- 将实测压测数据与 4 项故障注入日志/DB 核验结论写入 `mojing-backend/docs/LOAD_AND_CHAOS_REPORT.md`（精简真实数据表，不写废话）。

## 3. 退出条件与验证命令
1. 压测达标：普通 API 成功请求 **`P95 ≤ 500ms`**、5xx **`< 0.5%`**、压后内存/连接池回落基线；
2. 4 项故障注入 100% 通过并恢复所有服务健康（`curl --noproxy '*' -m 3` 检查 `:8000/gateway/health`、`:8011/health`、`:8012/health`、`:8003/readyz` 全部 `200`）；
3. `cd /home/yang/mojing/mojing-backend && go test -race ./...` 全绿。
4. 绿灯提交 `git commit`。
