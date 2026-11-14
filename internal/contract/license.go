package contract

// License 定义设备授权状态域（GET /api/mojing/devices/{id}/license）的黄金契约模块。
// 当用户未绑定目标设备时，处理器应直接在绑定校验阶段返回 DEVICE_NOT_BOUND，而不会去查询 device_licenses 表。
var License = Module{
	Name: "license",
	Seed: SeedUsers,
	Cases: []Case{
		{Name: "status without token", Method: "GET", Path: "/api/mojing/devices/" + missingDevice + "/license"},
		{Name: "status unbound", Method: "GET", Path: "/api/mojing/devices/" + missingDevice + "/license", Token: "a"},
		{Name: "status unbound other user", Method: "GET", Path: "/api/mojing/devices/" + missingDevice + "/license", Token: "b"},
	},
}
