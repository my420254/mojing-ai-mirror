package contract

// realtimeIssued 忽略每次签发的 Centrifugo JWT（token）及其动态过期时间戳（expires_at）。
// 在固定 RealtimeHMAC 密钥下，响应中的 user_id 与授权 channels 列表保持确定性并受契约严格比对。
var realtimeIssued = []string{"token", "expires_at"}

// Realtime 定义实时推送令牌域（POST /api/mojing/realtime/token）的黄金契约模块。
// 在录制脚本 record_self.sh 中通过环境变量 MOJING_CENTRIFUGE_TOKEN_HMAC_SECRET=RealtimeHMAC 注入测试密钥，
// 回放测试中则由 internal/realtime/contract_test.go 直接传入 RealtimeHMAC，从而覆盖：
//   - 未带 Bearer Token 鉴权拒绝；
//   - 默认订阅通道签发与指定合法用户通道（user:<UserA>:tasks）签发；
//   - 越权/非法频道名（"nope"）被策略拒绝；
//   - 非法 JSON 请求体校验报错。
//
// 说明：当 HMAC 密钥为空时返回 REALTIME_TOKEN_SECRET_UNRESOLVED 的分支未包含在本模块录制集中。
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
