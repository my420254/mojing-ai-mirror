// 文件定位：本地 EMQX / 开发期 MQTT Broker 适配器（internal/device/mqtt_local.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 当环境变量 MOJING_MQTT_PROVIDER=local 时，后端切换为直连本地自建 MQTT Broker（如 EMQX）：
//   - 注册设备时不再调用百度 IoT OpenAPI，而是本地生成 deterministic deviceKey（小写 device_code）与凭据；
//   - 下行发布与入站订阅时复用同一套 Broker URL / 账号密码 / TLS 配置。
package device

import (
	"fmt"
	"mojing-backend/internal/dbutil"
	"net"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"
)

// isLocalMQTTProvider 判断当前进程是否显式启用了本地 MQTT 模式（MOJING_MQTT_PROVIDER=local，忽略大小写）。
func isLocalMQTTProvider() bool {
	return strings.EqualFold(strings.TrimSpace(os.Getenv("MOJING_MQTT_PROVIDER")), "local")
}

// parseLocalBrokerEndpoint 解析本地 MQTT Broker 连接串，提取 host、port 与是否启用 TLS。
//
// 兼容格式：
//   - 无 scheme（如 "emqx:1883"）自动补全为 "tcp://emqx:1883"；
//   - ssl/tls/mqtts/wss scheme 识别为 useTLS=true，默认端口 8883，其余默认端口 1883；
//   - 显式端口则校验必须为正整数。
func parseLocalBrokerEndpoint(raw string) (host string, port int, useTLS bool, err error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return "", 0, false, fmt.Errorf("MOJING_MQTT_BROKER_URL is empty")
	}
	if !strings.Contains(trimmed, "://") {
		trimmed = "tcp://" + trimmed
	}
	u, err := url.Parse(trimmed)
	if err != nil || strings.TrimSpace(u.Host) == "" {
		return "", 0, false, fmt.Errorf("invalid MOJING_MQTT_BROKER_URL %q", raw)
	}
	scheme := strings.ToLower(strings.TrimSpace(u.Scheme))
	useTLS = scheme == "ssl" || scheme == "tls" || scheme == "mqtts" || scheme == "wss"
	h, p, splitErr := net.SplitHostPort(u.Host)
	if splitErr != nil {
		// URL 中未携带端口时按 TLS 与否分别回落至标准 MQTT 端口 8883 / 1883。
		h = u.Hostname()
		if useTLS {
			port = 8883
		} else {
			port = 1883
		}
	} else {
		port, err = strconv.Atoi(p)
		if err != nil || port <= 0 {
			return "", 0, false, fmt.Errorf("invalid mqtt broker port in %q", raw)
		}
	}
	return strings.TrimSpace(h), port, useTLS, nil
}

// localMQTTRegistrationCredential 在启用本地 MQTT 模式时，为新注册硬件生成本地 EMQX 接入凭证。
//
// 返回三元组 (credential, enabled, err)：
//   - 若未开启 local 模式或未配置 MOJING_MQTT_BROKER_URL，返回 (_, false, nil) 以便上层回退到百度 IoT；
//   - 开启后将 deviceCode 规范化为小写作为 mqtt_device_key，AuthAlgorithm 设为 "LOCAL_NONE"。
func localMQTTRegistrationCredential(deviceCode string) (registrationMQTTCredential, bool, error) {
	if !isLocalMQTTProvider() {
		return registrationMQTTCredential{}, false, nil
	}
	broker := strings.TrimSpace(os.Getenv("MOJING_MQTT_BROKER_URL"))
	if broker == "" {
		return registrationMQTTCredential{}, false, nil
	}
	host, port, useTLS, err := parseLocalBrokerEndpoint(broker)
	if err != nil {
		return registrationMQTTCredential{}, false, err
	}
	// 允许通过 MOJING_DEVICE_MQTT_USE_TLS 显式强制开启 TLS。
	if rawTLS := strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_USE_TLS")); rawTLS == "true" || rawTLS == "1" {
		useTLS = true
	}
	deviceKey := strings.ToLower(strings.TrimSpace(deviceCode))
	secret := dbutil.FirstText(strings.TrimSpace(os.Getenv("MOJING_MQTT_DEVICE_SECRET")), "local-dev-secret-"+deviceKey)
	return registrationMQTTCredential{
		Provider:      "local_mqtt",
		IoTCoreID:     dbutil.FirstText(strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_IOTCORE_ID")), "local-iot"),
		Region:        dbutil.FirstText(strings.TrimSpace(os.Getenv("MOJING_MQTT_REGION")), "local"),
		DeviceKey:     deviceKey,
		DeviceSecret:  secret,
		SecretRef:     "local:" + deviceKey,
		AuthAlgorithm: "LOCAL_NONE",
		BrokerHost:    host,
		BrokerPort:    port,
		UseTLS:        useTLS,
	}, true, nil
}

// loadLocalMQTTPublisherConfig 加载本地 MQTT 发布端/订阅端共用的 Broker 连接配置。
//
// 默认使用 "mojing-backend-pub-<pid>" 作为 ClientID（防止多实例部署时 EMQX 踢掉同 ClientID 连接），
// 并设置 8 秒连接超时与 8 秒发布超时。
func loadLocalMQTTPublisherConfig() (mqttPublisherConfig, bool) {
	if !isLocalMQTTProvider() {
		return mqttPublisherConfig{}, false
	}
	broker := strings.TrimSpace(os.Getenv("MOJING_MQTT_BROKER_URL"))
	if broker == "" {
		return mqttPublisherConfig{}, false
	}
	useTLS := strings.HasPrefix(strings.ToLower(broker), "ssl://") || strings.HasPrefix(strings.ToLower(broker), "tls://")
	if raw := strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_USE_TLS")); raw == "true" || raw == "1" {
		useTLS = true
	}
	return mqttPublisherConfig{
		Local:          true,
		BrokerURL:      broker,
		ClientID:       dbutil.FirstText(strings.TrimSpace(os.Getenv("MOJING_MQTT_CLIENT_ID")), fmt.Sprintf("mojing-backend-pub-%d", os.Getpid())),
		Username:       strings.TrimSpace(os.Getenv("MOJING_MQTT_USERNAME")),
		Password:       strings.TrimSpace(os.Getenv("MOJING_MQTT_PASSWORD")),
		UseTLS:         useTLS,
		ConnectTimeout: 8 * time.Second,
		PublishTimeout: 8 * time.Second,
	}, true
}
