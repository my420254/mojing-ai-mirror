# ADR-0001: Strangler Fig 双轨收口与 `pool == nil` 契约保留

- **状态**: 部分已演进（第 1、3 条生效；第 2 条 `pool == nil` HTTP 双轨与 `internal/contract` 已由 `mojing-route2-debloat` 正式退役，全面收敛为纯 PostgreSQL 单轨）
- **背景**: `mojing-backend` 通过 Strangler Fig（绞杀者模式）承接原 HotGo 网关路由与微信小程序历史接口协议。
- **决策**:
  1. **AppJSON 业务信封兼容**: `/api/*` 对外恒定返回 HTTP 200 与兼容数字业务码（`0` 成功、`-1` 未归类内部错误、`51` 参数校验、`53` 非法参数、`61` 鉴权过期刷新、`65` 不存在、`300` 业务规则冲突），并通过 `mojing_app_responses_total{route, code!="0"}` 暴露可观测告警；`/internal/agent/*` 使用标准 HTTP 状态码与 `AgentJSON`。
  2. **纯 PostgreSQL 单轨（已替代旧双轨）**: `internal/skincarecabinet`、`internal/skindiary`、`internal/deepreport`、`internal/skinanalysis` 全面走本地 PostgreSQL 单轨（失败即显式报错）；旧 `pool == nil` HTTP 代理分支与 `internal/contract` 静态回放桩已退役删除。
  3. **`media.Stable.Rewrite` 容错**: 反查 `media_assets` 失败时保留原始预签名 URL 而非阻断整页列表返回。
