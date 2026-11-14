package contract

import (
	"context"

	"github.com/jackc/pgx/v5/pgxpool"
)

// behaviorEvent 为一条字段完整、符合 schema_version=1 规范的合法前端埋点事件 JSON。
const behaviorEvent = `{"schema_version":1,"event_id":"evt_contract_1","mini_session_id":"sess1","page_view_id":"pv1","page_id":"page.home","event_type":"action","trigger_id":"home.tap","occurred_at":1735689600000,"app_version":"1.0.0"}`

// behaviorInvalid 故意缺少必填字段 page_view_id，用于验证批量上报时单条校验失败与部分成功统计逻辑。
const behaviorInvalid = `{"schema_version":1,"event_id":"evt_contract_bad","mini_session_id":"sess1","page_id":"page.home","event_type":"action","trigger_id":"home.tap","occurred_at":1735689600000,"app_version":"1.0.0"}`

// Behavior 定义小程序前端行为埋点批量上报域（POST /api/v1/app-events/batch）的黄金契约模块。
// 注意该路由位于 /api/v1 下而非 /api/mojing，因此由 internal/behavior 通过 ReplayRoutes 挂载至 r.API。
// 覆盖场景：未鉴权拦截、非法 JSON 拒绝、空数组处理、非法事件统计、首次入库（accepted）、
// 重复 event_id 幂等去重（duplicate）以及合法与非法事件混合批次的部分接收响应。
var Behavior = Module{
	Name: "behavior",
	Seed: SeedBehavior,
	Cases: []Case{
		{Name: "batch without token", Method: "POST", Path: "/api/v1/app-events/batch", Body: `{"events":[]}`},
		{Name: "batch bad json", Method: "POST", Path: "/api/v1/app-events/batch", Token: "a", Body: `not-json`},
		{Name: "batch empty", Method: "POST", Path: "/api/v1/app-events/batch", Token: "a", Body: `{"events":[]}`},
		{Name: "batch invalid", Method: "POST", Path: "/api/v1/app-events/batch", Token: "a",
			Body: `{"events":[` + behaviorInvalid + `]}`},
		{Name: "batch accepted", Method: "POST", Path: "/api/v1/app-events/batch", Token: "a",
			Body: `{"events":[` + behaviorEvent + `]}`},
		{Name: "batch duplicate", Method: "POST", Path: "/api/v1/app-events/batch", Token: "a",
			Body: `{"events":[` + behaviorEvent + `]}`},
		{Name: "batch mixed", Method: "POST", Path: "/api/v1/app-events/batch", Token: "a",
			Body: `{"events":[` + behaviorInvalid + `,{"schema_version":1,"event_id":"evt_contract_2","mini_session_id":"sess1","page_view_id":"pv1","page_id":"page.home","event_type":"enter","trigger_id":"home.enter","occurred_at":1735689600000,"app_version":"1.0.0"}]}`},
	},
}

// SeedBehavior 清除 dashboard.app_behavior_events 中所有以 evt_contract_ 开头的历史埋点事件，
// 保证每次回放时 evt_contract_1 均作为新事件被首次接收（accepted=1），随后第二条用例再触发去重（duplicate=1）。
func SeedBehavior(ctx context.Context, db *pgxpool.Pool) error {
	if _, err := db.Exec(ctx, `delete from dashboard.app_behavior_events where event_id like 'evt_contract_%'`); err != nil {
		return err
	}
	return SeedUsers(ctx, db)
}
