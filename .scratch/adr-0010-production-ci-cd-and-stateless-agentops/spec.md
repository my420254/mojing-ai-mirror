# SDD Spec: 三端生产级无状态化、A/B 热开关、反馈闭环与双层 CI/CD 门禁（ADR-0010）

Status: ready-for-agent
ADR: `/home/yang/mojing/mojing_agent/docs/adr/ADR-0010-stateless-agentops-and-ci-cd-gates.md`

## 一、不可妥协的硬要求（Non-Negotiables）

1. **只读与防篡改红线**：
   - `mojing_agent/eval/golden/*.py`、`mojing_agent/eval/reports/*`、`mojing-backend/migrations/*` 100% 只读严禁修改；
   - `mojing_agent/eval/regression/production_bad_cases.jsonl` 与 `mojing_agent/eval/calibration/judge_human_gold.jsonl` 预置标准答案严禁删改或弱化；
   - 主 Agent 常驻 6 核心工具及全部领域工具的模型可见 JSON Schema 保持 100% 不变；
   - 三端既有单元测试严禁删除断言或用 `skip` / `noqa` 压错，新增能力一律通过 Red-Green-Refactor TDD 落地。
2. **禁止伪装与静默兜底**：
   - 删除 `eval/replay_and_shadow.py` 中用字数估算 Token 的假兜底，必须采集 `MojingSessionLoop` 真实模型 `usage_metadata`；
   - 删除 `mojing_agent/Dockerfile` 与 `entrypoint.sh` 中私自后台启动容器内嵌单机 `redis-server` 的反模式；
   - 小程序 `scripts/upload-ci.cjs` 在缺少 `WECHAT_CI_PRIVATE_KEY` 等凭证时必须明确打印原因并以非 0 退出码失败，严禁打印假成功。
3. **水平无状态与安全红线**：
   - 严禁配置任何 Staging 环境直连生产数据库；
   - 公开免鉴权探针（`/health`、`/healthz`、`/readyz`）严禁返回 `active_sessions` 等租户/会话标识列表；
   - `mojing-backend` 新增反馈路由必须严格遵守 `go-backend.md` 的 `pool != nil`（PG 归属校验）与 `pool == nil`（HTTP 契约测试）双轨规范。

---

## 二、跨端核心契约（Specification）

### 1. Redis 无状态会话回溯与动态 A/B 覆盖（`mojing_agent`）
- **相邻轮信号 Redis Key**：`mojing:obs:last_turn:{session_id}`，值为 JSON `{"trace_id": "...", "user_message": "..."}`，TTL `7200` 秒；支持传入异步 `redis_client`（如 `c.redis`），Redis 不可达时打 `logger.warning` 并回退进程内 `_SESSION_LAST_TRACE`。
- **动态 A/B 实验覆盖 Redis Hash**：`mojing:ab:overrides`，支持字段 `<exp_name>:enabled`（`"1"`/`"0"`）与 `<exp_name>:ratio`（`"0.0"`~`"1.0"`），带进程内 `5.0s` 短缓存防热路径频繁网络往返；提供 `await evaluate_experiments_async(*, tenant_key: str, redis_client: Any = None, overrides: Mapping[str, str] | None = None) -> dict[str, str]`，不重启服务即可秒级切流/回滚。
- **Prometheus 导出指标**：在 `/metrics` 导出 `mojing_ab_exposures_total{experiment,variant}` 与 `mojing_ab_proxy_events_total{experiment,variant,event}`。
- **探针与优雅排空**：
  - `GET /health` & `GET /healthz`：返回 `200 {"ok": true, "status": "ok"}`（不含 `active_sessions`）；
  - `GET /readyz`：容器就绪且未处于 `app.state.draining` 时返回 `200 {"ok": true, "ready": true}`；进入 `shutdown()` 排空期或未初始化时返回 `503 {"ok": false, "ready": false, "reason": "draining"|"not_initialized"}`；`shutdown()` 置 `draining=True` 后轮询等待 `rate_limiter` 在途请求归零（上限 `MOJING_SHUTDOWN_DRAIN_SECONDS`，默认 `15s`）再释放连接池。

### 2. 跨端消息赞/踩反馈接口（`mojing-backend` $\rightarrow$ `mojing_agent`）
- **Go 网关端（Bearer JWT 鉴权）**：
  - `POST /api/mojing/chat/sessions/:session_id/messages/:message_id/feedback`
  - 请求体：`{"rating": "up" | "down", "trace_id": "可选", "comment": "可选"}`（`rating` 非 `"up"`/`"down"` 返回 `400`）；
  - 当 `h.db != nil`：校验 `chat_sessions` 属于当前 `user_id`（不匹配返回 `404`），若 `trace_id` 为空则尝试从 `chat_messages` 查询对应消息关联 `trace_id`（仍为空则以 `msg_<message_id>` 兜底标识或要求非空）；当 `h.db == nil`：直接转发；
  - 调用 `IngressClient.SubmitFeedback(ctx, FeedbackRequest{...})` 请求 `POST {agentBaseURL}/agent/feedback`（携带内部网关鉴权头 `X-Internal-Gateway-Secret` / 既有内部鉴权头与 `X-Tenant-Key`）。
- **Python Agent 端（内部网关鉴权）**：
  - `POST /agent/feedback`：校验 `AgentFeedbackPayload`，还原 `ab_variants` 并调用 `record_user_feedback(...)` 同步打点 Prometheus 与 Langfuse，返回 `200 {"ok": true, "trace_id": "...", "rating": "..."}`。

### 3. 生产级 Trace 重放与抽样飞轮 CLI（`mojing_agent/eval/`）
- `Mojing/runtime/session_loop.py`：在 `MojingSessionLoop.run` 中累加每个流式 `AssistantMessageChunk.usage_metadata` 的 `input_tokens` 与 `output_tokens` 存入 `self.last_usage`。
- `eval/replay_and_shadow.py`：
  - 将 `snapshot["history"]` 正确转换为 `UserMessage` / `AssistantMessage` 写入 `loop.messages`；
  - 读取真实 `loop.last_usage`（删除 `len(user_input) + 50` 假估算）；
  - 支持 `--trace-id <id>`（从 Langfuse 拉取单条线上 Trace 重放）与 `--with-judge`（在 CLI 中启用二元 CoT 裁判输出胜率对比）。
- `eval/run_offline_sample_flywheel.py`：
  - 支持 `--from-langfuse-hours <int>` 直连拉取线上 Trace 列表；
  - 新增 `promote_candidate_to_regression(...)` 及 CLI `--promote-case-id <id>`，经 `load_regression_cases` + `verify_regression_append_only` 校验通过后安全追加至回归集。

### 4. 容器化与 Monorepo 双层 GitHub Actions 流水线（`/home/yang/mojing/.github/workflows/`）
- `mojing_agent/Dockerfile` & `entrypoint.sh`：移除 `simpleclaw`/`admin` 与内置 `redis-server`，使用非 root 用户与 `/healthz` 探针。
- `mojing-backend/Dockerfile`：多阶段构建 `mojing-server` 与 `mojing-worker`，非 root 运行。
- `/home/yang/mojing/.github/workflows/ci.yml`（Monorepo PR 快门禁，按路径过滤触发三端 Job）：
  - `agent-ci`（`mojing_agent/**`）：`eval/golden/` 只读校验 + `verify_regression_append_only` + `compileall` + `run_arch_watchdog.sh` + `pytest tests/ -q` + `docker build ./mojing_agent`；
  - `backend-ci`（`mojing-backend/**`）：`go vet ./...` + `go test -race -count=1 ./...` + `docker build ./mojing-backend`；
  - `miniprogram-ci`（`MagicMirrorFrontEndV2/**`）：`npm ci` + `typecheck` + `test:realtime` + `build` + 条件触发 `upload:ci` 体验版上传。
- `/home/yang/mojing/.github/workflows/eval-gate.yml`（主干/发版真模型评测门禁）：运行 `regression` 回归集 + `calibrate_judge.py` + `release_gate.py`。
- `MagicMirrorFrontEndV2/scripts/upload-ci.cjs`：基于 `miniprogram-ci` 的命令行体验版上传脚本。

---

## 三、独立 TDD 工单执行顺序

1. `issues/01-stateless-session-signals-dynamic-ab-and-graceful-probes.md`
2. `issues/02-end-to-end-message-feedback-api-bridge.md`
3. `issues/03-production-trace-replay-and-langfuse-flywheel-cli.md`
4. `issues/04-stateless-dockerfiles-and-three-repo-github-actions.md`
5. `issues/05-cross-repo-live-e2e-and-production-gate-audit.md`
