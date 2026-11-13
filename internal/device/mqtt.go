package device

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"

	"mojing-backend/internal/devicemqtt"
)

// ErrMQTTDisabled means device downlink publish is not wired in this process.
var ErrMQTTDisabled = errors.New("device mqtt disabled")

type mqttMessage struct {
	Topic   string
	QOS     byte
	Payload map[string]any
}

var (
	mqttDisabledLogged sync.Once
	mqttClient         mqtt.Client
	mqttClientMu       sync.Mutex
)

type mqttPublisherConfig struct {
	BrokerURL      string
	IoTCoreID      string
	DeviceKey      string
	DeviceSecret   string
	Algorithm      string
	UseTLS         bool
	ConnectTimeout time.Duration
	PublishTimeout time.Duration
}

func loadMQTTPublisherConfig() (mqttPublisherConfig, bool) {
	broker := strings.TrimSpace(os.Getenv("MOJING_MQTT_BROKER_URL"))
	if broker == "" {
		return mqttPublisherConfig{}, false
	}
	cfg := mqttPublisherConfig{
		BrokerURL:      broker,
		IoTCoreID:      strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_IOTCORE_ID")),
		DeviceKey:      strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_DEVICE_KEY")),
		DeviceSecret:   strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_DEVICE_SECRET")),
		Algorithm:      strings.ToUpper(firstNonEmptyStr(os.Getenv("MOJING_DEVICE_MQTT_AUTH_ALGORITHM"), "MD5")),
		UseTLS:         strings.HasPrefix(strings.ToLower(broker), "ssl://") || strings.HasPrefix(strings.ToLower(broker), "tls://"),
		ConnectTimeout: 8 * time.Second,
		PublishTimeout: 8 * time.Second,
	}
	if raw := strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_USE_TLS")); raw == "true" || raw == "1" {
		cfg.UseTLS = true
	}
	if cfg.IoTCoreID == "" || cfg.DeviceKey == "" || cfg.DeviceSecret == "" {
		return mqttPublisherConfig{}, false
	}
	if p, err := strconv.Atoi(strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_PUBLISH_TIMEOUT_SECONDS"))); err == nil && p > 0 {
		cfg.PublishTimeout = time.Duration(p) * time.Second
	}
	return cfg, true
}

// publishMQTT attempts a device downlink without blocking the HTTP handler.
func publishMQTT(ctx context.Context, msg mqttMessage) error {
	cfg, ok := loadMQTTPublisherConfig()
	if !ok {
		mqttDisabledLogged.Do(func() {
			slog.Default().Warn("device mqtt publish disabled (set MOJING_MQTT_BROKER_URL and backend mqtt identity)")
		})
		return ErrMQTTDisabled
	}
	go func() {
		if err := publishMQTTSync(cfg, msg); err != nil {
			slog.Default().WarnContext(ctx, "device mqtt publish failed", "topic", msg.Topic, "err", err)
		}
	}()
	return nil
}

func publishMQTTSync(cfg mqttPublisherConfig, msg mqttMessage) error {
	client, err := getMQTTClient(cfg)
	if err != nil {
		return err
	}
	if strings.TrimSpace(msg.Topic) == "" {
		return errors.New("device mqtt topic is empty")
	}
	payload, err := json.Marshal(msg.Payload)
	if err != nil {
		return err
	}
	token := client.Publish(msg.Topic, msg.QOS, false, payload)
	if !token.WaitTimeout(cfg.PublishTimeout) {
		return fmt.Errorf("device mqtt publish timeout after %s", cfg.PublishTimeout)
	}
	return token.Error()
}

func getMQTTClient(cfg mqttPublisherConfig) (mqtt.Client, error) {
	mqttClientMu.Lock()
	defer mqttClientMu.Unlock()
	if mqttClient != nil && mqttClient.IsConnected() {
		return mqttClient, nil
	}
	auth := devicemqtt.GenerateAuth(cfg.IoTCoreID, cfg.DeviceKey, cfg.DeviceSecret, cfg.Algorithm)
	opts := mqtt.NewClientOptions()
	opts.AddBroker(cfg.BrokerURL)
	opts.SetClientID(auth.ClientID)
	opts.SetUsername(auth.Username)
	opts.SetPassword(auth.Password)
	opts.SetCleanSession(true)
	opts.SetAutoReconnect(true)
	opts.SetConnectTimeout(cfg.ConnectTimeout)
	opts.SetProtocolVersion(4)
	if cfg.UseTLS {
		opts.SetTLSConfig(&tls.Config{MinVersion: tls.VersionTLS12})
	}
	client := mqtt.NewClient(opts)
	token := client.Connect()
	if !token.WaitTimeout(cfg.ConnectTimeout + 2*time.Second) {
		return nil, fmt.Errorf("device mqtt connect timeout")
	}
	if err := token.Error(); err != nil {
		return nil, err
	}
	mqttClient = client
	return client, nil
}
