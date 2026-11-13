package contract

import (
	"context"

	"github.com/jackc/pgx/v5/pgxpool"
)

const (
	missingDevice  = "00000000-0000-4000-8000-0000000000d1"
	missingPairing = "00000000-0000-4000-8000-0000000000d2"
	devicePhone    = "13800138000"
)

var pairingVolatile = []string{"pairing_session_id", "pairing_token", "expires_at"}

// Devices covers my-devices (empty), pairing create, and bind/command errors
// when the device row does not exist. User A has a phone so bind reaches
// DEVICE_NOT_FOUND; user B does not, so pairing create stops at USER_PHONE_REQUIRED.
var Devices = Module{
	Name: "devices",
	Seed: SeedDevices,
	Cases: []Case{
		{Name: "my without token", Method: "GET", Path: "/api/mojing/devices/my"},
		{Name: "my empty", Method: "GET", Path: "/api/mojing/devices/my", Token: "a"},
		{Name: "my other user", Method: "GET", Path: "/api/mojing/devices/my", Token: "b"},

		{Name: "pairing without token", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Body: `{}`},
		{Name: "pairing invalid operation", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Token: "a",
			Body: `{"operation_type":"nope"}`},
		{Name: "pairing reconfigure missing device", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Token: "a",
			Body: `{"operation_type":"reconfigure"}`},
		{Name: "pairing reconfigure unbound", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Token: "a",
			Body: `{"operation_type":"reconfigure","device_id":"` + missingDevice + `"}`},
		{Name: "pairing create without phone", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Token: "b", Body: `{}`},
		{Name: "pairing create", Method: "POST", Path: "/api/mojing/device-pairing/sessions", Token: "a",
			Body: `{"device_hint":"mirror"}`, Ignore: pairingVolatile},
		{Name: "pairing status missing", Method: "GET", Path: "/api/mojing/device-pairing/sessions/" + missingPairing, Token: "a"},

		{Name: "bind without token", Method: "POST", Path: "/api/mojing/devices/" + missingDevice + "/bind", Body: `{}`},
		{Name: "bind missing device", Method: "POST", Path: "/api/mojing/devices/" + missingDevice + "/bind", Token: "a", Body: `{}`},
		{Name: "snapshot unbound", Method: "GET", Path: "/api/mojing/devices/" + missingDevice + "/snapshot", Token: "a"},
		{Name: "command unbound", Method: "POST", Path: "/api/mojing/devices/" + missingDevice + "/commands", Token: "a",
			Body: `{"command_id":"c1","command":"set_volume","data":{"volume":1}}`},
		{Name: "set default unbound", Method: "POST", Path: "/api/mojing/devices/" + missingDevice + "/default", Token: "a"},
		{Name: "unbind missing", Method: "DELETE", Path: "/api/mojing/devices/" + missingDevice + "/bind", Token: "a"},
	},
}

// SeedDevices resets fixture users and gives user A a phone so pairing create
// and bind pass the phone check.
func SeedDevices(ctx context.Context, db *pgxpool.Pool) error {
	if err := SeedUsers(ctx, db); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `
		update backend.users set mobile = null, has_phone_identity = false
		where mobile = $1 and id <> $2`, devicePhone, UserA); err != nil {
		return err
	}
	if _, err := db.Exec(ctx, `delete from backend.device_pairing_sessions where user_id in ($1, $2)`, UserA, UserB); err != nil {
		return err
	}
	_, err := db.Exec(ctx, `
		update backend.users set mobile = $2, has_phone_identity = true where id = $1`, UserA, devicePhone)
	return err
}
