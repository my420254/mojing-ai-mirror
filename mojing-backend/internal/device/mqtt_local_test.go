package device

import (
	"bytes"
	"context"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"
)

func TestLocalMQTTRegistrationCredential(t *testing.T) {
	t.Setenv("MOJING_MQTT_PROVIDER", "")
	t.Setenv("MOJING_MQTT_BROKER_URL", "")
	if _, ok, err := localMQTTRegistrationCredential("MJ-001"); err != nil || ok {
		t.Fatalf("expected disabled when env unset, got ok=%v err=%v", ok, err)
	}

	t.Setenv("MOJING_MQTT_PROVIDER", "local")
	t.Setenv("MOJING_MQTT_BROKER_URL", "tcp://127.0.0.1:1883")
	cred, ok, err := localMQTTRegistrationCredential("MJ_LOCAL_01")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if !ok {
		t.Fatalf("expected ok=true when MOJING_MQTT_PROVIDER=local")
	}
	if cred.Provider != "local_mqtt" || cred.DeviceKey != "mj_local_01" {
		t.Fatalf("unexpected cred: %+v", cred)
	}
	if cred.BrokerHost != "127.0.0.1" || cred.BrokerPort != 1883 || cred.UseTLS {
		t.Fatalf("unexpected broker endpoint: %+v", cred)
	}
}

func TestLoadLocalMQTTPublisherConfig(t *testing.T) {
	t.Setenv("MOJING_MQTT_PROVIDER", "local")
	t.Setenv("MOJING_MQTT_BROKER_URL", "tcp://127.0.0.1:1883")
	t.Setenv("MOJING_MQTT_CLIENT_ID", "test-pub-1")

	cfg, ok := loadMQTTPublisherConfig()
	if !ok {
		t.Fatalf("expected loadMQTTPublisherConfig ok=true")
	}
	if !cfg.Local || cfg.BrokerURL != "tcp://127.0.0.1:1883" || cfg.ClientID != "test-pub-1" {
		t.Fatalf("unexpected local publisher config: %+v", cfg)
	}
}

func TestParseDeviceTopic(t *testing.T) {
	cases := []struct {
		topic   string
		key     string
		channel string
		ok      bool
	}{
		{"$iot/mj001/user/status", "mj001", "status", true},
		{"$iot/mj001/user/response", "mj001", "response", true},
		{"$iot/mj001/user/command", "", "", false},
		{"$iot//user/status", "", "", false},
		{"other/mj001/user/status", "", "", false},
	}
	for _, tc := range cases {
		key, ch, ok := parseDeviceTopic(tc.topic)
		if key != tc.key || ch != tc.channel || ok != tc.ok {
			t.Fatalf("parseDeviceTopic(%q) = (%q,%q,%v), want (%q,%q,%v)",
				tc.topic, key, ch, ok, tc.key, tc.channel, tc.ok)
		}
	}
}

func TestMergeJSONBodyBoundedAndSafe(t *testing.T) {
	gin.SetMode(gin.TestMode)
	// Empty/nil body returns empty map without panic.
	if out := mergeJSONBody(nil); len(out) != 0 {
		t.Fatalf("expected empty map for nil context, got %+v", out)
	}
	oversized := `{"pad":"` + strings.Repeat("a", (1<<20)+1024) + `"}`
	rec := httptest.NewRecorder()
	c, _ := gin.CreateTestContext(rec)
	c.Request = httptest.NewRequest(http.MethodPost, "/internal/devices/presence", strings.NewReader(oversized))
	// Truncated >1MiB payload fails JSON parse cleanly instead of panicking or reading unboundedly.
	if out := mergeJSONBody(c); len(out) != 0 {
		t.Fatalf("expected oversized truncated body to ignore unmarshal error cleanly, got %+v", out)
	}
}

func TestHandleInboundMQTTMessageRecoversAndLogs(t *testing.T) {
	var buf bytes.Buffer
	orig := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&buf, nil)))
	defer slog.SetDefault(orig)

	var h Handler
	// Unknown channel is dropped cleanly with zero warn/error logs.
	h.handleInboundMQTTMessage(context.Background(), "$iot/mj001/user/command", []byte("{not-json"))
	if buf.Len() != 0 {
		t.Fatalf("expected no logs for ignored topic, got %s", buf.String())
	}

	// Malformed JSON logs structured invalid_json warning and returns without panicking.
	h.handleInboundMQTTMessage(context.Background(), "$iot/mj001/user/status", []byte("{not-json"))
	if !strings.Contains(buf.String(), "device.mqtt.inbound.invalid_json") {
		t.Fatalf("expected invalid_json warning log, got %s", buf.String())
	}

	// Nil pool inside MQTTState triggers recover guard and logs device.mqtt.inbound.panic.
	buf.Reset()
	h.handleInboundMQTTMessage(context.Background(), "$iot/mj001/user/status", []byte(`{"online_state":"online"}`))
	if !strings.Contains(buf.String(), "device.mqtt.inbound.panic") {
		t.Fatalf("expected panic recovery log on nil pool, got %s", buf.String())
	}

	// Disabled local MQTT subscriber returns nil cleanly without blocking.
	t.Setenv("MOJING_MQTT_PROVIDER", "")
	if err := h.StartMQTTSubscriber(context.Background()); err != nil {
		t.Fatalf("StartMQTTSubscriber(disabled) = %v", err)
	}
}
