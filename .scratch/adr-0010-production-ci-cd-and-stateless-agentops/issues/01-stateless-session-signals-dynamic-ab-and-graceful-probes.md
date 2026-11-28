# Ticket 01: 无状态跨实例会话信号、Redis 动态 A/B 热开关、Prometheus 导出与优雅排空探针

Status: resolved
Depends-On: none
Spec: `/home/yang/mojing/.scratch/adr-0010-production-ci-cd-and-stateless-agentops/spec.md`

## 一、目标与边界

消除 `mojing_agent` 单机进程内状态孤岛，确保多 Worker（`UVICORN_WORKERS > 1`）与双副本滚动更新下：
1. 相邻轮重述/纠错信号跨实例 100% 共享不丢失；
2. A/B 实验比例支持通过 Redis 动态热更新（秒级切 `0%` 回滚无需重启），且 4 类代理指标正式导出至 Prometheus `/metrics`；
3. 公开探针脱敏（移除 `active_sessions` 泄露），拆分 `/healthz` 与 `/readyz` 并实现停机排空（Graceful Drain）。

## 二、TDD 实施步骤（先写红灯单测 `tests/infra/test_stateless_ab_signals_and_drain.py`，再写实现）

### 1. 跨 Worker 会话回溯信号（`Mojing/infra/eval_rubrics.py` & `Mojing/api/turn_runner.py`）
- 新增 `async def detect_and_backlink_session_signals_async(telemetry: Any, *, session_id: str, current_trace_id: str | None, current_user_message: str = "", user_corrected: bool = False, redis_client: Any = None) -> dict[str, str | None]`（保留原同步 `detect_and_backlink_session_signals` 兼容既有单测）：
  - 若传入 `redis_client`：使用 Redis Key `mojing:obs:last_turn:{session_id}` 读取上一轮 JSON `{"trace_id": ..., "user_message": ...}`，并写入当前轮（`ex=7200`）；若 Redis 报错则 `logger.warning` 并回退内存 `_SESSION_LAST_TRACE`；
  - 验证模拟双实例（清空进程内存 `_SESSION_LAST_TRACE`、仅共享同一个 Fake/Real Redis）时，第 1 轮在实例 A、第 2 轮重述在实例 B 仍能准确为上一轮 `trace_id` 打上 `user_reformulated_next_turn` 与 `user_corrected_next_turn`！
- 在 `Mojing/api/turn_runner.py` 中切换为 `await detect_and_backlink_session_signals_async(..., redis_client=getattr(c, "redis", None))`。

### 2. Redis 动态 A/B 热开关与 Prometheus `/metrics` 导出（`Mojing/infra/ab_experiment.py`、`Mojing/infra/llm_obs.py`、`Mojing/api/routes/health.py`）
- `ab_experiment.py`：
  - 新增 `async def load_experiments_dynamic(redis_client: Any = None) -> tuple[ExperimentConfig, ...]` 与 `async def evaluate_experiments_async(*, tenant_key: str, redis_client: Any = None, overrides: Mapping[str, str] | None = None) -> dict[str, str]`（并提供 `clear_ab_override_cache_for_tests()`）；
  - 从 Redis Hash `mojing:ab:overrides`（带 5.0 秒本地短缓存）读取 `<exp_name>:enabled` 与 `<exp_name>:ratio` 覆盖环境变量默认值；当 `prompt_advisor_ab:enabled="1"` 时即使环境变量未开也能动态激活实验，设 `ratio="0.0"` 时秒级切回 `control`；
  - `turn_runner.py` 改为调用 `await evaluate_experiments_async(tenant_key=tenant_key, redis_client=getattr(c, "redis", None))`。
- `llm_obs.py` & `health.py`：
  - 使用 `prometheus_client.Counter`（或集成入现有 `/metrics` 注册表）正式导出 `mojing_ab_exposures_total`（labels: `experiment, variant`）与 `mojing_ab_proxy_events_total`（labels: `experiment, variant, event`），确保 `GET /metrics` 文本中包含上述真实指标样本。

### 3. 探针脱敏与停机优雅排空（`Mojing/api/routes/health.py` & `Mojing/api/server.py`）
- `GET /health` 与新增 `GET /healthz`：返回 `200 {"ok": True, "status": "ok"}`，**严禁包含 `active_sessions` 字段**（检查既有单测是否断言 `ok: True`，确保兼容）。
- 新增 `GET /readyz`：
  - 当 `getattr(request.app.state, "draining", False)` 为 `True` 或 `getattr(request.app.state, "container", None)` 为 `None` 时，返回 `503 {"ok": False, "ready": False, "reason": ...}`；否则返回 `200 {"ok": True, "ready": True}`。
- `Mojing/api/server.py` 的 `startup()` / `shutdown()`：
  - `startup()` 置 `app.state.draining = False`；
  - `shutdown()` 第一步立即置 `app.state.draining = True`，轮询 `rate_limiter` 的 `current_inflight`（每 `0.1s` 检查一次，上限 `float(os.getenv("MOJING_SHUTDOWN_DRAIN_SECONDS", "15"))`），待在途流归零或超时后再关闭容器资源。

## 三、验收标准

1. `PYTHONPATH=/home/yang/mojing/mojing_agent .venv/bin/python -m pytest tests/infra/test_stateless_ab_signals_and_drain.py tests/infra/test_implicit_feedback_and_ab_metrics.py tests/infra/test_eval_rubrics.py -q` 100% 通过。
