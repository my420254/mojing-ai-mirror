package contract

// Firmware 定义设备固件升级域（GET .../firmware/latest 与 POST .../firmware/ota）的黄金契约模块。
// 验证未携带令牌（401）以及调用方未绑定目标设备（missingDevice）时的权限与绑定校验拦截契约。
var Firmware = Module{
	Name: "firmware",
	Seed: SeedUsers,
	Cases: []Case{
		{Name: "latest without token", Method: "GET", Path: "/api/mojing/devices/" + missingDevice + "/firmware/latest"},
		{Name: "latest unbound", Method: "GET", Path: "/api/mojing/devices/" + missingDevice + "/firmware/latest", Token: "a"},
		{Name: "ota unbound", Method: "POST", Path: "/api/mojing/devices/" + missingDevice + "/firmware/ota", Token: "a",
			Body: `{"source":"app"}`},
		{Name: "ota without token", Method: "POST", Path: "/api/mojing/devices/" + missingDevice + "/firmware/ota",
			Body: `{"source":"app"}`},
	},
}
