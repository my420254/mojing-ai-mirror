# Mojing Backend L2 MVP 阶梯压测与故障注入验收报告

> 实测日期：2026-12-11 | 被测链路：`nginx :8000` → `mojing-server :8011` / `mojing-worker :8012` → 本地 PostgreSQL 18 + Redis 6379 + Kafka

## 一、L2 MVP 阶梯压测（`10 → 30 → 60 → 0` 并发）

压测工具：`go run ./scripts/load_test -base-url http://127.0.0.1:8000 -metrics-url http://127.0.0.1:8011/metrics -token <jwt> -stage-sec 10 -cooldown-sec 5`（同时提供 k6 等价脚本 `scripts/load_test/k6_load_test.js`）。

被测认证接口：`/api/mojing/auth/me`、`/api/mojing/tasks`、`/api/mojing/chat/sessions`、`/api/mojing/skincare-cabinet/products`。

| 指标 | 硬门槛（L2 MVP） | 实测结果 | 结论 |
| :--- | :--- | :--- | :--- |
| 总请求数 / 吞吐 | — | 29,358 req / **975.7 RPS** | PASS |
| HTTP 5xx 错误率 | `< 0.5%` | **0.000%** (`0 / 29,358`) | PASS |
| 业务错误率 (`code != 0`) | `< 0.5%` | **0.000%** (`0 / 29,358`) | PASS |
| 成功请求 P50 延迟 | — | **7.73 ms** | PASS |
| 成功请求 P95 延迟 | `≤ 500 ms` | **14.09 ms** | PASS |
| 成功请求 P99 延迟 | — | **20.76 ms** | PASS |
| Goroutines（基线 → 峰值 → 压后冷却） | 无泄漏回落 | `55 → 120 → 109` | PASS |
| Heap Alloc（基线 → 峰值 → 压后冷却） | 无 OOM 回落 | `1.68 MB → 5.58 MB → 4.77 MB` | PASS |

## 二、4 项真实故障注入实测结论

| 故障注入项 | 注入方式 | 预期行为 | 实测日志 / DB 证据 | 结论 |
| :--- | :--- | :--- | :--- | :--- |
| **1. 运行期 Redis 断连降级** | 通过独立本地代理 `127.0.0.1:26379 → 6379` 启动 `mojing-server :18011`，随后 `kill -9` 代理模拟运行期 Redis 宕机 | `/health` 暴露 `503 REDIS_UNAVAILABLE`，核心读接口无感回源 PG 返回 `HTTP 200 (code=0)`，0 全站 500 | `/health -> HTTP=503 REDIS_UNAVAILABLE`；`/api/mojing/auth/me`、`/tasks`、`/chat/sessions`、`/skincare-cabinet/products` 全部 `HTTP=200, code=0` | PASS |
| **2. 外部下游 502 / 超时熔断** | `go test -v -race ./internal/upstream/...` 真实本地 `httptest.Server` 连续注入 5 次 502 | 触发 `sony/gobreaker/v2` 熔断器打开，第 6 次请求快速失败返回 `CB_CIRCUIT_OPEN` 且不穿透下游，0 静默假数据 | `TestCircuitBreakerTripsOn5xxAndIgnores404 PASS (0.06s)`；404 不误触发，5 次 502 后第 6 次直接熔断 | PASS |
| **3. 20 并发双击幂等去重** | 20 并发线程携带相同 `idempotency_key` 冲击 `:8000/internal/agent/chat-messages` | PG 部分唯一索引 `(user_id, idempotency_key) WHERE deleted=false` 生效，仅落 1 条记录且返回同一 `message_id` | 20/20 `HTTP 200`，全部返回同一 `chat_message_b2fd4fd914eb`；`psql` 核验 `backend.chat_messages` 行数 `= 1` | PASS |
| **4. Worker `kill -9` 断点续跑** | 对运行中 `mojing-worker`（PID `148299`）执行 `kill -9`，核验 `:8012` 失活后经 `dev_stack.sh up` 拉起（PID `172553`） | 5 个 Kafka 消费组与 PG 任务状态无死锁恢复，`card_json.revision` 单调递增 | `AFTER KILL -9: 000 DOWN` → 重启后 `skin_analysis`/`skincare_cabinet`/`deep_research`/`skin_diary`/`hardware_dialogue` 全组恢复，`:8012/health=200`，`go test -race ./...` 全绿 | PASS |
