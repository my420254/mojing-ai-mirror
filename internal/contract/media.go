package contract

const missingAsset = "00000000-0000-4000-8000-0000000000aa"

// Media covers /media/assets when object storage is off
// (MOJING_VOLC_TOS_ENABLED=false). Presign answers MEDIA_STORAGE_UNCONFIGURED.
// A device id is rejected before storage is touched.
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
