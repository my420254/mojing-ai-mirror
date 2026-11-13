package contract

// SkinPhotos covers POST /skin-photos/process against UpstreamStub's
// POST /api/process. image_url noface is 422, boom is 500, bad is not JSON.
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
