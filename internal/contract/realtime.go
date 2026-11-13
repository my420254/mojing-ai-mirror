package contract

// realtimeIssued ignores the JWT and its expiry. Both change on every request;
// user_id and channels stay fixed for the fixture HMAC.
var realtimeIssued = []string{"token", "expires_at"}

// Realtime covers POST /realtime/token. record_self.sh sets
// MOJING_CENTRIFUGE_TOKEN_HMAC_SECRET to RealtimeHMAC, so a configured server
// issues a token. An empty secret answers REALTIME_TOKEN_SECRET_UNRESOLVED
// before any channel check; that branch is not in this recording.
var Realtime = Module{
	Name: "realtime",
	Seed: SeedUsers,
	Cases: []Case{
		{Name: "token without bearer", Method: "POST", Path: "/api/mojing/realtime/token", Body: `{}`},
		{Name: "token issued", Method: "POST", Path: "/api/mojing/realtime/token", Token: "a", Body: `{}`, Ignore: realtimeIssued},
		{Name: "token one channel", Method: "POST", Path: "/api/mojing/realtime/token", Token: "a",
			Body: `{"channels":["user:` + UserA + `:tasks"]}`, Ignore: realtimeIssued},
		{Name: "token denied channel", Method: "POST", Path: "/api/mojing/realtime/token", Token: "a",
			Body: `{"channels":["nope"]}`},
		{Name: "token bad json", Method: "POST", Path: "/api/mojing/realtime/token", Token: "a", Body: `not-json`},
	},
}
