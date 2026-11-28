# Ticket 02: 跨端用户消息赞/踩反馈 API 闭环（`mojing-backend` -> `mojing_agent`）

Status: resolved
Depends-On: issues/01-stateless-session-signals-dynamic-ab-and-graceful-probes.md
Spec: `/home/yang/mojing/.scratch/adr-0010-production-ci-cd-and-stateless-agentops/spec.md`

## 一、目标与边界

打通真实用户显式反馈（Thumbs Up / Thumbs Down）从客户端经 `mojing-backend` Bearer JWT 鉴权与会话归属校验，转发至 `mojing_agent` `/agent/feedback` 并写入 Langfuse 与 Prometheus A/B 计数器的完整生产链路。

## 二、TDD 实施步骤（先写 Python + Go 双端红灯单测，再写实现）

### 1. `mojing_agent` 内部反馈端点（`Mojing/api/schemas.py` & `Mojing/api/routes/chat.py`）
- 先写红灯单测 `tests/api/test_agent_feedback_endpoint.py`（覆盖无内部网关鉴权头返回 `401/403`、非法 `rating` 返回 `400/422`、合法 `rating="down"` 成功调用 `record_user_feedback` 并使 `/metrics` 的 `mojing_ab_proxy_events_total{...,event="thumbs_down"}` +1）。
- 在 `Mojing/api/schemas.py` 定义 `AgentFeedbackPayload`：
  - `trace_id: str`（必填非空）
  - `session_id: str = ""`
  - `message_id: str = ""`
  - `rating: Literal["up", "down"]`
  - `comment: str = ""`
  - `ab_variants: dict[str, str] | None = None`
- 在 `Mojing/api/routes/chat.py` 新增 `@router.post("/agent/feedback")`：
  - 提取 `X-Tenant-Key`（或请求体 `user_id`），若 `ab_variants` 未传则调用 `await evaluate_experiments_async(tenant_key=tenant_key, redis_client=getattr(c, "redis", None))`；
  - 调用 `record_user_feedback(get_telemetry(), trace_id=..., session_id=..., rating=..., comment=..., ab_variants=...)`；
  - 返回 `200 {"ok": True, "trace_id": payload.trace_id, "rating": payload.rating}`。

### 2. `mojing-backend` 鉴权路由与双轨转发（`internal/agent/ingress.go` & `internal/chat/feedback.go` & `internal/chat/handler.go`）
- 先写 Go 表格驱动红灯单测 `internal/chat/feedback_test.go`（覆盖：未登录 `401`、非法 `rating` `400`、`pool == nil` HTTP 契约模式正常转发至 Mock Agent `/agent/feedback`、下游 Agent 返回 `502/500` 时诚实透传错误而非假成功）。
- 在 `internal/agent/ingress.go` 为 `IngressClient` 新增 `SubmitFeedback(ctx context.Context, req FeedbackRequest) error`：
  - 绑定显式超时（如 `5 * time.Second`，严禁复用 10 分钟流式超时），携带内部网关鉴权头请求 `POST {c.baseURL}/agent/feedback`；非 2xx 时用 `fmt.Errorf("submit agent feedback: %w", ...)` 返回带状态码错误（严禁同时打日志又返回 error，严格遵守 `go-backend.md` Handle Errors Once）。
- 在 `internal/chat/handler.go` 的 `Register(g *gin.RouterGroup)` 挂载：
  `g.POST("/chat/sessions/:session_id/messages/:message_id/feedback", h.submitMessageFeedback)`
- 在 `internal/chat/feedback.go` 实现 `submitMessageFeedback`：
  - 校验 `rating` 仅允许 `"up"` 或 `"down"`；
  - 当 `h.db != nil` 时，用参数化查询校验 `session_id` 属于当前认证 `userID`（不匹配返回 `404`）；若客户端未传 `trace_id`，优先查询消息关联元数据或回退为确定性标识 `msg:<message_id>`；
  - 当 `h.db == nil` 时保留契约测试分支直接调用 `h.ingress.SubmitFeedback(ctx, ...)`（若 `h.ingress` 未配置则返回明确未配置错误，严禁假装成功）。
- 同步在 `internal/contract/fixtures.go` 中按需补充 `POST /agent/feedback` 契约桩（若契约回放测试需要）。

## 三、验收标准

1. Python：`PYTHONPATH=/home/yang/mojing/mojing_agent .venv/bin/python -m pytest tests/api/test_agent_feedback_endpoint.py -q` 通过。
2. Go：`cd /home/yang/mojing/mojing-backend && go vet ./... && go test -race -count=1 ./internal/agent/... ./internal/chat/...` 通过。
