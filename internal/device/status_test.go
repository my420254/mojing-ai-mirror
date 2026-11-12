package device

import (
	"testing"
	"time"
)

func TestStatusRequestAcceptsAgentAndBackendKeys(t *testing.T) {
	if got := (StatusRequest{DeviceIDAlt: float64(42)}).id(); got != "42" {
		t.Fatalf("camelCase numeric id = %q", got)
	}
	if got := (StatusRequest{DeviceID: " abc "}).id(); got != "abc" {
		t.Fatalf("snake_case id = %q", got)
	}
	if got := (StatusRequest{DeviceCodeAl: "MM-1"}).code(); got != "MM-1" {
		t.Fatalf("device code = %q", got)
	}
}

func TestStatusFieldsMatchHotGo(t *testing.T) {
	battery := 80
	when := time.Date(2026, 11, 12, 14, 0, 0, 0, time.UTC)
	fields := statusRow{
		DeviceCode: "MM-1", OnlineState: "Online", MQTTState: "connected",
		Battery: &battery, LastConnected: &when,
	}.fields()
	want := []string{
		"battery_level", "signal_strength", "status", "mqtt_status", "firmware_version", "device_name",
		"current_volume", "current_brightness", "color_temp_percentage", "last_connect_time", "last_mqtt_message_time",
	}
	if len(fields) != len(want) {
		t.Fatalf("field count = %d", len(fields))
	}
	for _, key := range want {
		if _, ok := fields[key]; !ok {
			t.Fatalf("missing %s", key)
		}
	}
	if fields["device_name"] != "MM-1" || fields["status"] != 1 || fields["mqtt_status"] != 1 {
		t.Fatalf("fields = %#v", fields)
	}
	if fields["last_mqtt_message_time"] != nil {
		t.Fatal("nil time must stay null")
	}
}
