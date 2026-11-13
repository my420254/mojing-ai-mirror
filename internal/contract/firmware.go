package contract

// Firmware covers latest and ota for a device the caller has not bound.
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
