package contract

// missingAsset 为数据库中不存在的媒体资产占位 UUID，用于验证 GET 与 complete 接口的 404 契约。
const missingAsset = "00000000-0000-4000-8000-0000000000aa"

// Media 定义媒体资产域（/api/mojing/media/assets*）在关闭火山引擎 TOS 对象存储
// （MOJING_VOLC_TOS_ENABLED=false）前提下的黄金契约模块。
// 覆盖要点：
//   - 未鉴权拦截；
//   - 预签名创建接口在携带未绑定 device_id 时应优先于存储开关检查并拒绝；
//   - 存储未启用时预签名返回 MEDIA_STORAGE_UNCONFIGURED；
//   - 服务端代理上传缺失 multipart 文件报错，以及不存在资产的查询与完成确认 404 契约。
var Media = Module{
	Name: "media",
	Seed: SeedUsers,
	Cases: []Case{
		{Name: "create without token", Method: "POST", Path: "/api/mojing/media/assets", Body: `{}`},
		{Name: "create unconfigured", Method: "POST", Path: "/api/mojing/media/assets", Token: "a", Body: `{}`},
		{Name: "create unbound device", Method: "POST", Path: "/api/mojing/media/assets", Token: "a",
			Body: `{"device_id":"` + missingDevice + `"}`},
		{Name: "upload without file", Method: "POST", Path: "/api/mojing/media/assets/upload", Token: "a"},
		{Name: "get missing", Method: "GET", Path: "/api/mojing/media/assets/" + missingAsset, Token: "a"},
		{Name: "get without token", Method: "GET", Path: "/api/mojing/media/assets/" + missingAsset},
		{Name: "complete missing", Method: "POST", Path: "/api/mojing/media/assets/" + missingAsset + "/complete", Token: "a"},
	},
}
