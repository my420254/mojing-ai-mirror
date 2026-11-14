package device

import (
	"context"
	"errors"
	"os"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"

	"mojing-backend/internal/cache"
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

func TestCapturePhotoRejectsBeforeDBInsert(t *testing.T) {
	h := NewHandler(nil)
	if _, err := h.createCommand(context.Background(), "cmd-1", "dev-1", "usr-1", "app", "capture_photo", map[string]any{}, "tr-1", true); err == nil || err.Error() != "CAPTURE_UPLOAD_PREPARE_UNAVAILABLE" {
		t.Fatalf("expected CAPTURE_UPLOAD_PREPARE_UNAVAILABLE before DB insert, got %v", err)
	}
}

func TestPublishMQTTDisabledUnconfigured(t *testing.T) {
	t.Setenv("MOJING_MQTT_BROKER_URL", "")
	if err := publishMQTT(context.Background(), mqttMessage{Topic: "$iot/k/user/command"}); !errors.Is(err, ErrMQTTDisabled) {
		t.Fatalf("expected ErrMQTTDisabled, got %v", err)
	}
}

func TestDeviceCacheAndPipelineInvalidation(t *testing.T) {
	addr := os.Getenv("REDIS_TEST_ADDR")
	if addr == "" {
		addr = "127.0.0.1:16379"
	}
	rdb := redis.NewClient(&redis.Options{Addr: addr, DB: 14})
	defer rdb.Close()
	if err := rdb.Ping(context.Background()).Err(); err != nil {
		t.Skipf("redis unavailable at %s: %v", addr, err)
	}
	store := cache.New(rdb, "device-unit-"+t.Name())
	h := NewHandler(nil).WithCache(store)
	defer h.invalidateDeviceCache(context.Background(), "dev-42")

	if _, err := cache.GetOrLoadJSON(context.Background(), store, "device_snapshot", deviceSnapshotCacheKey("dev-42"),
		time.Minute, 0, func(context.Context) (map[string]any, error) {
			return map[string]any{"device_id": "dev-42", "lifecycle_state": "activated"}, nil
		}, nil, nil); err != nil {
		t.Fatalf("warm snapshot: %v", err)
	}
	if _, err := cache.GetOrLoadJSON(context.Background(), store, "device_status", deviceStatusCacheKey("dev-42"),
		time.Minute, 0, func(context.Context) (map[string]any, error) {
			return map[string]any{"device_name": "Mirror42"}, nil
		}, nil, nil); err != nil {
		t.Fatalf("warm status: %v", err)
	}

	snap, err := h.deviceSnapshot(context.Background(), "dev-42")
	if err != nil || snap["device_id"] != "dev-42" {
		t.Fatalf("expected cached snapshot, got %+v err=%v", snap, err)
	}
	h.invalidateDeviceCache(context.Background(), "dev-42")
	for _, k := range []string{store.Key(deviceSnapshotCacheKey("dev-42")), store.Key(deviceStatusCacheKey("dev-42"))} {
		if exists, _ := rdb.Exists(context.Background(), k).Result(); exists != 0 {
			t.Fatalf("expected %s deleted by invalidateDeviceCache", k)
		}
	}
}

func TestNonUUIDDeviceIDReturnsDomainErrorBeforeDB(t *testing.T) {
	h := NewHandler(nil)
	if err := h.ensureBound(context.Background(), "usr-1", "nonexistent-dev-1"); err == nil || err.Error() != "DEVICE_NOT_BOUND" {
		t.Fatalf("expected DEVICE_NOT_BOUND, got %v", err)
	}
	if err := h.ensureDeviceBindable(context.Background(), "nonexistent-dev-1"); err == nil || err.Error() != "DEVICE_NOT_FOUND" {
		t.Fatalf("expected DEVICE_NOT_FOUND, got %v", err)
	}
	if _, err := h.unbindForUser(context.Background(), "nonexistent-dev-1", "usr-1", "user_request", "tr-1"); err == nil || err.Error() != "DEVICE_NOT_BOUND" {
		t.Fatalf("expected DEVICE_NOT_BOUND, got %v", err)
	}
}
