package contract

import (
	"context"

	"github.com/jackc/pgx/v5/pgxpool"
)

const behaviorEvent = `{"schema_version":1,"event_id":"evt_contract_1","mini_session_id":"sess1","page_view_id":"pv1","page_id":"page.home","event_type":"action","trigger_id":"home.tap","occurred_at":1735689600000,"app_version":"1.0.0"}`

const behaviorInvalid = `{"schema_version":1,"event_id":"evt_contract_bad","mini_session_id":"sess1","page_id":"page.home","event_type":"action","trigger_id":"home.tap","occurred_at":1735689600000,"app_version":"1.0.0"}`

// Behavior covers POST /api/v1/app-events/batch: empty, invalid, accepted,
// and a second post of the same event_id counted as a duplicate.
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

// SeedBehavior drops contract event ids so a replay accepts evt_contract_1 again.
func SeedBehavior(ctx context.Context, db *pgxpool.Pool) error {
	if _, err := db.Exec(ctx, `delete from dashboard.app_behavior_events where event_id like 'evt_contract_%'`); err != nil {
		return err
	}
	return SeedUsers(ctx, db)
}
