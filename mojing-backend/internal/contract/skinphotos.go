package contract

// SkinPhotos 定义皮肤照片预处理域（POST /api/mojing/skin-photos/process）的黄金契约模块，
// 对接 UpstreamStub 模拟的图像分析服务（POST /api/process）。
// 通过请求体中的 imageUrl 魔术值触发上游不同返回态：
//   - "noface" -> 上游返回 422（无人脸检出）；
//   - "boom"   -> 上游返回 500（服务内部异常）；
//   - "bad"    -> 上游返回非法 JSON（验证响应解析容错）；
//   - 其他 URL  -> 正常返回处理后 URL、region（默认/指定）与尺寸 [640, 480]。
var SkinPhotos = Module{
	Name: "skin-photos",
	Seed: SeedUsers,
	Cases: []Case{
		{Name: "process without token", Method: "POST", Path: "/api/mojing/skin-photos/process",
			Body: `{"imageUrl":"https://img.example/face.jpg"}`},
		{Name: "process missing image", Method: "POST", Path: "/api/mojing/skin-photos/process", Token: "a", Body: `{}`},
		{Name: "process default region", Method: "POST", Path: "/api/mojing/skin-photos/process", Token: "a",
			Body: `{"imageUrl":"https://img.example/face.jpg"}`},
		{Name: "process region", Method: "POST", Path: "/api/mojing/skin-photos/process", Token: "a",
			Body: `{"imageUrl":"https://img.example/cheek.jpg","region":"脸颊"}`},
		{Name: "process other user", Method: "POST", Path: "/api/mojing/skin-photos/process", Token: "b",
			Body: `{"imageUrl":"https://img.example/face.jpg"}`},
		{Name: "process no face", Method: "POST", Path: "/api/mojing/skin-photos/process", Token: "a",
			Body: `{"imageUrl":"noface"}`},
		{Name: "process upstream 500", Method: "POST", Path: "/api/mojing/skin-photos/process", Token: "a",
			Body: `{"imageUrl":"boom"}`},
		{Name: "process upstream bad json", Method: "POST", Path: "/api/mojing/skin-photos/process", Token: "a",
			Body: `{"imageUrl":"bad"}`},
	},
}
