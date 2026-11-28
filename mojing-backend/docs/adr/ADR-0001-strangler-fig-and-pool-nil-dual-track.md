# ADR-0001: Strangler Fig 双轨收口与 `pool == nil` 契约保留

- **状态**: 已采纳（生产冻结边界）
- **背景**: `mojing-backend` 通过 Strangler Fig（绞杀者模式）承接原 HotGo 网关路由与微信小程序历史接口协议。
- **决策**:
  1. **AppJSON 业务信封兼容**: `/api/*` 对外恒定返回 HTTP 200 与兼容数字业务码（`0` 成功、`-1` 未归类内部错误、`51` 参数校验、`53` 非法参数、`61` 鉴权过期刷新、`65` 不存在、`300` 业务规则冲突），并通过 `mojing_app_responses_total{route, code!="0"}` 暴露可观测告警；`/internal/agent/*` 使用标准 HTTP 状态码与 `AgentJSON`。
  2. **Postgres 优先 + `pool == nil` 双轨保留**: `internal/skincarecabinet`、`internal/skindiary`、`internal/deepreport`、`internal/skinanalysis` 在 `pool != nil` 时走本地 PostgreSQL 主路径（失败即显式报错，绝不静默回退污染读视图）；同时保留 `pool == nil` 的 HTTP 上游路径以支撑解耦契约回放测试（`contract_test.go`），禁止以单轨化为名删除 `pool == nil` 分支。
  3. **`media.Stable.Rewrite` 容错**: 反查 `media_assets` 失败时保留原始预签名 URL 而非阻断整页列表返回。
