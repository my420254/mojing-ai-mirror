# ADR-0010: 无状态水平扩展、端到端反馈闭环与双层 CI/CD 自动化门禁

- **状态**：Accepted（2026-11-28）
- **关联决策**：[ADR-0006](./ADR-0006-stateless-tools-redis-idempotency-and-memory-ttl.md)、[ADR-0009](./ADR-0009-agentops-closed-loop-and-regression-flywheel.md)

## 一、背景与问题（Context）

在 ADR-0009 完成离线回归集、二元 CoT 裁判与沙箱重放原型后，按大厂生产级多副本滚动发布（Rolling Update）与持续集成/持续交付（CI/CD）标准复盘，暴露出以下“单机作坊态”短板：

1. **有状态内存孤岛阻碍水平扩展与滚动更新**：
   - 相邻轮重述/纠错回溯缓存（`_SESSION_LAST_TRACE`）与 A/B 代理指标（`_AB_PROXY_COUNTS`）驻留在单进程字典，多 Worker 或滚动更新切流时跨实例信号丢失、重启清零；
   - A/B 实验开关与分流比例仅读环境变量，无法在不重启进程的情况下秒级将异常实验流量切回 `0%`；
   - 免鉴权 `/health` 暴露内部 `active_sessions` 列表，且缺少 `/readyz` 摘流与 SIGTERM 在途 SSE 流排空（Graceful Drain）。
2. **线上用户负反馈（Thumbs Down）缺少端到端 HTTP 通路**：
   - 仅有内部函数 `record_user_feedback`，缺少 `mojing-backend` 鉴权校验并转发至 `mojing_agent` `/agent/feedback` 的生产路由。
3. **重放器与抽样飞轮存在工程断点**：
   - `eval/replay_and_shadow.py` 多轮 `history` 误调不存在的 `loop.session.add_message`，且 Token 统计因 `loop.last_usage` 未接线退化为字数估算；`run_offline_sample_flywheel.py` 缺少直连 Langfuse 拉取与候选样本晋升命令。
4. **容器构建失修且三端无自动化 CI 门禁**：
   - `mojing_agent/Dockerfile` 仍引用已删目录（`simpleclaw`、`admin`）并内嵌单机 `redis-server`；`mojing-backend` 缺标准多阶段 `Dockerfile`；三端仓库均无 `.github/workflows` 自动门禁与小程序 `miniprogram-ci` 自动上传脚本。

## 二、架构决策（Decision）

1. **业务进程彻底无状态化 + 滚动更新就绪排空**：
   - 跨轮会话信号追踪迁入 Redis（`mojing:obs:last_turn:{session_id}`，2h TTL，Redis 故障时降级内存并告警）；
   - A/B 实验配置支持 Redis Hash `mojing:ab:overrides` 动态覆盖（带 5s 进程内短缓存防热路径抖动），实现零重启秒级回滚；A/B 曝光与 4 类业务代理指标正式导出至 Prometheus `/metrics`；
   - 探针分离为脱敏 `/healthz`（存活）与 `/readyz`（就绪，收到停机信号立即返回 `503` 摘流并等待在途请求排空）。
2. **打通跨端赞/踩反馈闭环**：
   - `mojing-backend` 新增 `POST /api/mojing/chat/sessions/:session_id/messages/:message_id/feedback`（保持 PG 归属校验与 `pool == nil` HTTP 契约双轨），经内部网关鉴权转发至 `mojing_agent` `POST /agent/feedback`。
3. **补齐生产级重放真实计量与飞轮晋升 CLI**：
   - `MojingSessionLoop` 真实聚合模型流式 `usage_metadata`，删除字数估算假兜底；修复 `loop.messages` 多轮历史构造；打通 `--trace-id` / `--from-langfuse-hours` 与候选集 `promote` 原子晋升。
4. **双层 GitHub Actions 门禁 + 无状态容器 + `miniprogram-ci` 持续交付**：
   - **PR 快门禁（`ci.yml`，每次 Push/PR 必跑，零 LLM 成本）**：防篡改校验（`eval/golden/` 只读 + `verify_regression_append_only`）、`arch_watchdog`、全量单测（`pytest` / `go test -race` / `npm test`）与 `docker build`；
   - **发布/主干评测门禁（`eval-gate.yml`）**：并发运行真模型回归集、Judge Kappa 校准与 `release_gate.py`，不达标阻断合入与发版；
   - **环境红线**：严禁预发（Staging）或重放环境直连生产数据库，线上长尾验证一律通过 `SideEffectFreeToolWrapper` 零副作用沙箱执行。
