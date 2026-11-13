package contract

// License covers GET /devices/{id}/license. With no binding the handler
// answers DEVICE_NOT_BOUND and does not read device_licenses.
var License = Module{
	Name: "license",
	Seed: SeedUsers,
	Cases: []Case{
		{Name: "status without token", Method: "GET", Path: "/api/mojing/devices/" + missingDevice + "/license"},
		{Name: "status unbound", Method: "GET", Path: "/api/mojing/devices/" + missingDevice + "/license", Token: "a"},
		{Name: "status unbound other user", Method: "GET", Path: "/api/mojing/devices/" + missingDevice + "/license", Token: "b"},
	},
}
