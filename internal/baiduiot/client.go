// Package baiduiot provisions Baidu IoT Core device identities during registration.
package baiduiot

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"time"
)

const maxResponseBytes = 1 << 20

var deviceNamePattern = regexp.MustCompile(`^[A-Za-z0-9_-]{1,40}$`)

type Config struct {
	Endpoint         string
	AccessKey        string
	SecretKey        string
	IoTCoreID        string
	Region           string
	DeviceTemplateID string
	BrokerHost       string
	BrokerPort       int
	UseTLS           bool
	AuthAlgorithm    string
	Timeout          time.Duration
}

func ConfigFromEnv() (Config, bool) {
	cfg := Config{
		Endpoint:         strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_ENDPOINT")),
		AccessKey:        strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_ACCESS_KEY")),
		SecretKey:        strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_SECRET_KEY")),
		IoTCoreID:        strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_CORE_ID")),
		Region:           strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_REGION")),
		DeviceTemplateID: strings.TrimSpace(os.Getenv("MOJING_BAIDU_IOT_DEVICE_TEMPLATE_ID")),
		BrokerHost:       strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_BROKER_HOST")),
		AuthAlgorithm:    strings.ToUpper(firstNonEmpty(os.Getenv("MOJING_DEVICE_MQTT_AUTH_ALGORITHM"), "MD5")),
		Timeout:          10 * time.Second,
	}
	if p := strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_BROKER_PORT")); p != "" {
		fmt.Sscanf(p, "%d", &cfg.BrokerPort)
	}
	if cfg.BrokerPort == 0 {
		cfg.BrokerPort = 1884
	}
	cfg.UseTLS = os.Getenv("MOJING_DEVICE_MQTT_USE_TLS") == "true" || cfg.BrokerPort == 1884
	if cfg.Endpoint == "" || cfg.AccessKey == "" || cfg.SecretKey == "" || cfg.IoTCoreID == "" || cfg.Region == "" || cfg.DeviceTemplateID == "" {
		return cfg, false
	}
	if cfg.BrokerHost == "" {
		cfg.BrokerHost = fmt.Sprintf("%s.iot.%s.baidubce.com", cfg.IoTCoreID, cfg.Region)
	}
	return cfg, true
}

type ProvisionInput struct {
	DeviceCode string
	TraceID    string
}

type ProvisionResult struct {
	Provider         string
	IoTCoreID        string
	Region           string
	MQTTDeviceKey    string
	MQTTDeviceSecret string
	MQTTSecretRef    string
	AuthAlgorithm    string
	BrokerHost       string
	BrokerPort       int
	UseTLS           bool
}

type Client struct {
	cfg        Config
	httpClient *http.Client
}

func NewClient(cfg Config) *Client {
	return &Client{cfg: cfg, httpClient: &http.Client{Timeout: cfg.Timeout}}
}

func (c *Client) ProvisionDevice(ctx context.Context, in ProvisionInput) (ProvisionResult, error) {
	deviceName := strings.TrimSpace(in.DeviceCode)
	if !deviceNamePattern.MatchString(deviceName) {
		return ProvisionResult{}, errors.New("BAIDU_IOT_DEVICE_NAME_INVALID")
	}
	body, _ := json.Marshal(map[string]any{
		"name": deviceName, "templateId": c.cfg.DeviceTemplateID, "authType": "SIGNATURE", "desc": "mojing device " + deviceName,
	})
	path := fmt.Sprintf("/v1/iotcore/%s/device/new", url.PathEscape(c.cfg.IoTCoreID))
	var created struct {
		Name      string `json:"name"`
		SecretKey string `json:"secretKey"`
	}
	if err := c.call(ctx, http.MethodPost, path, body, in.TraceID, &created); err != nil {
		return ProvisionResult{}, err
	}
	if created.Name == "" {
		created.Name = deviceName
	}
	if strings.TrimSpace(created.SecretKey) == "" {
		return ProvisionResult{}, errors.New("BAIDU_IOT_DEVICE_SECRET_MISSING")
	}
	return ProvisionResult{
		Provider: "baidu-iot", IoTCoreID: c.cfg.IoTCoreID, Region: c.cfg.Region,
		MQTTDeviceKey: created.Name, MQTTDeviceSecret: created.SecretKey,
		MQTTSecretRef: "secret://baidu-iot/device/" + created.Name,
		AuthAlgorithm: c.cfg.AuthAlgorithm, BrokerHost: c.cfg.BrokerHost,
		BrokerPort: c.cfg.BrokerPort, UseTLS: c.cfg.UseTLS,
	}, nil
}

func (c *Client) call(ctx context.Context, method, path string, body []byte, traceID string, out any) error {
	endpoint, err := url.Parse(c.cfg.Endpoint)
	if err != nil || endpoint.Host == "" {
		return errors.New("BAIDU_IOT_ENDPOINT_INVALID")
	}
	endpoint.Path = strings.TrimRight(endpoint.Path, "/") + path
	var bodyReader io.Reader
	if len(body) > 0 {
		bodyReader = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, endpoint.String(), bodyReader)
	if err != nil {
		return err
	}
	if len(body) > 0 {
		req.Header.Set("Content-Type", "application/json")
	}
	if traceID != "" {
		req.Header.Set("X-Trace-Id", traceID)
	}
	// Baidu OpenAPI auth omitted here — deployments with BAIDU_IOT credentials configured
	// expect the gateway or sidecar to sign requests; raw keys without signing return API errors.
	req.SetBasicAuth(c.cfg.AccessKey, c.cfg.SecretKey)
	resp, err := c.httpClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	limited := io.LimitReader(resp.Body, maxResponseBytes+1)
	raw, _ := io.ReadAll(limited)
	if resp.StatusCode >= 400 {
		return fmt.Errorf("BAIDU_IOT_API_ERROR status=%d", resp.StatusCode)
	}
	if out != nil && len(raw) > 0 {
		return json.Unmarshal(raw, out)
	}
	return nil
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v)
		}
	}
	return ""
}
