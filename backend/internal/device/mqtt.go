// 文件定位：MQTT 下行指令发布路由（支持本地 EMQX 与百度 IoT Core 双通道）（internal/device/mqtt.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 负责维护全局复用的 paho.mqtt.golang 发布客户端单例，并将指令下发到 $iot/<deviceKey>/user/command 主题。
// 关键工程设计：使用 context.WithoutCancel 隔离 HTTP 客户端瞬时断连，确保已触发的下行发布能等待至 PublishTimeout，
// 从而让数据库中的指令状态（sent vs publish_failed）准确反映真实 Broker 投递结果。
package device

import (
	"context"
	"crypto/hmac"
	"crypto/md5"
	"crypto/sha256"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"mojing-backend/internal/dbutil"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"
)

// ErrMQTTDisabled 表示当前进程未配置任何可用 MQTT Broker（本地或百度 IoT），下行发布处于禁用态。
// 上层 createCommand 在遇到此哨兵错误时会保留指令记录为 accepted 状态而不标记为 publish_failed（兼容纯 DB 测试环境）。
var ErrMQTTDisabled = errors.New("device mqtt disabled")

// mqttMessage 封装单条待发布的 MQTT 下行消息。
type mqttMessage struct {
	Topic   string         // 目标 MQTT Topic，例如 $iot/<deviceKey>/user/command
	QOS     byte           // MQTT 服务质量等级（本系统下行指令统一使用 QoS 1 至少一次投递）
	Payload map[string]any // 待序列化为 JSON 的业务指令载荷
}

var (
	mqttDisabledLogged sync.Once   // 保证未配置 MQTT 的告警日志全生命周期仅打印一次，避免刷屏
	mqttClient         mqtt.Client // 进程级复用的 MQTT 发布客户端单例
	mqttClientMu       sync.Mutex  // 保护 mqttClient 懒初始化与断线重连时的并发安全
)

// mqttPublisherConfig 汇总本地 EMQX 与百度 IoT Core 两种发布模式所需的连接与认证参数。
type mqttPublisherConfig struct {
	Local          bool          // true 表示本地 EMQX 直连模式；false 表示百度 IoT Core 签名认证模式
	BrokerURL      string        // Broker 地址，如 tcp://127.0.0.1:1883 或 ssl://xxx.iot.gz.baidubce.com:1884
	ClientID       string        // 本地模式下的 MQTT ClientID
	Username       string        // 本地模式下的用户名（可选）
	Password       string        // 本地模式下的密码（可选）
	IoTCoreID      string        // 百度 IoT 实例 ID
	DeviceKey      string        // 百度 IoT 服务端发布身份使用的 DeviceKey
	DeviceSecret   string        // 百度 IoT 服务端发布身份使用的 DeviceSecret
	Algorithm      string        // 百度 IoT 签名算法（MD5 或 SHA256）
	UseTLS         bool          // 是否启用 TLS 1.2+ 加密传输
	ConnectTimeout time.Duration // TCP/TLS + CONNACK 建连超时时间
	PublishTimeout time.Duration // PUBACK 等待超时时间（默认 8 秒，可通过环境变量覆写）
}

// loadMQTTPublisherConfig 按优先级加载 MQTT 发布端配置。
// 优先检查本地模式（MOJING_MQTT_PROVIDER=local），未启用时回退加载百度 IoT Core 环境变量配置。
func loadMQTTPublisherConfig() (mqttPublisherConfig, bool) {
	if localCfg, ok := loadLocalMQTTPublisherConfig(); ok {
		return localCfg, true
	}
	broker := strings.TrimSpace(os.Getenv("MOJING_MQTT_BROKER_URL"))
	if broker == "" {
		return mqttPublisherConfig{}, false
	}
	cfg := mqttPublisherConfig{
		BrokerURL:      broker,
		IoTCoreID:      strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_IOTCORE_ID")),
		DeviceKey:      strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_DEVICE_KEY")),
		DeviceSecret:   strings.TrimSpace(os.Getenv("MOJING_DEVICE_MQTT_DEVICE_SECRET")),
		Algorithm:      strings.ToUpper(dbutil.FirstText(os.Getenv("MOJING_DEVICE_MQTT_AUTH_ALGORITHM"), "MD5")),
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

// publishMQTT 执行异步隔离的设备下行消息发布：
// 通过 context.WithoutCancel 隔离来自外部 HTTP 客户端断连导致的瞬时上下文取消，
// 最多等待 PublishTimeout (+1s 缓冲) 以获取准确的 Broker PUBACK 结果，
// 从而保障数据库中的指令状态（sent / publish_failed）与真实网络投递结果保持一致。
func publishMQTT(ctx context.Context, msg mqttMessage) error {
	cfg, ok := loadMQTTPublisherConfig()
	if !ok {
		mqttDisabledLogged.Do(func() {
			slog.Default().Warn("device mqtt publish disabled (set MOJING_MQTT_BROKER_URL and backend mqtt identity)")
		})
		return ErrMQTTDisabled
	}
	pubCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), cfg.PublishTimeout+time.Second)
	defer cancel()
	// 使用容量为 1 的缓冲 channel，防止 pubCtx 超时先返回后后台 goroutine 写入阻塞泄漏。
	done := make(chan error, 1)
	go func() {
		done <- publishMQTTSync(cfg, msg)
	}()
	select {
	case err := <-done:
		if err != nil {
			slog.Default().WarnContext(pubCtx, "device mqtt publish failed", "topic", msg.Topic, "err", err)
		}
		return err
	case <-pubCtx.Done():
		err := fmt.Errorf("device mqtt publish timeout after %s", cfg.PublishTimeout)
		slog.Default().WarnContext(pubCtx, "device mqtt publish timed out", "topic", msg.Topic, "err", err)
		return err
	}
}

// publishMQTTSync 同步获取 MQTT 客户端连接并将 Payload 序列化为 JSON 发布（retained=false）。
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
	// retained 固定为 false：控制指令不可作为保留消息滞留在 Broker，防止设备重连后重复执行历史旧指令。
	token := client.Publish(msg.Topic, msg.QOS, false, payload)
	if !token.WaitTimeout(cfg.PublishTimeout) {
		return fmt.Errorf("device mqtt publish timeout after %s", cfg.PublishTimeout)
	}
	return token.Error()
}

// getMQTTClient 获取或懒初始化进程级复用的 mqtt.Client。
// 若已有客户端且处于 IsConnected() 状态则直接复用；否则加互斥锁创建新连接并启用 AutoReconnect。
func getMQTTClient(cfg mqttPublisherConfig) (mqtt.Client, error) {
	mqttClientMu.Lock()
	defer mqttClientMu.Unlock()
	if mqttClient != nil && mqttClient.IsConnected() {
		return mqttClient, nil
	}
	opts := mqtt.NewClientOptions()
	opts.AddBroker(cfg.BrokerURL)
	if cfg.Local {
		opts.SetClientID(cfg.ClientID)
		if cfg.Username != "" {
			opts.SetUsername(cfg.Username)
			opts.SetPassword(cfg.Password)
		}
	} else {
		// 百度 IoT Core 认证：按 thingidp@<iotCoreID>|<deviceKey>|<ts>|<algo> 规则生成签名凭证。
		auth := generateMQTTAuth(cfg.IoTCoreID, cfg.DeviceKey, cfg.DeviceSecret, cfg.Algorithm)
		opts.SetClientID(auth.ClientID)
		opts.SetUsername(auth.Username)
		opts.SetPassword(auth.Password)
	}
	opts.SetCleanSession(true)
	opts.SetAutoReconnect(true)
	opts.SetConnectTimeout(cfg.ConnectTimeout)
	opts.SetProtocolVersion(4) // 显式指定 MQTT 3.1.1 协议版本以兼容百度 IoT Core 与 EMQX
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
	if mqttClient != nil {
		mqttClient.Disconnect(50)
	}
	mqttClient = client
	return client, nil
}

type mqttAuthInfo struct {
	ClientID  string
	Username  string
	Password  string
	Timestamp int64
}

func generateMQTTAuth(iotCoreID, deviceKey, deviceSecret, algorithm string) mqttAuthInfo {
	algorithm = strings.ToUpper(strings.TrimSpace(algorithm))
	if algorithm == "" {
		algorithm = "MD5"
	}
	const timestamp int64 = 0
	clientID := deviceKey
	if len(clientID) > 23 {
		clientID = clientID[:23]
	}
	username := fmt.Sprintf("thingidp@%s|%s|%d|%s", iotCoreID, deviceKey, timestamp, algorithm)
	signContent := fmt.Sprintf("%s&%d&%s%s", deviceKey, timestamp, algorithm, deviceSecret)
	password := mqttMD5Hex(signContent)
	if algorithm == "SHA256" {
		password = mqttHMACSHA256Hex(deviceSecret, signContent)
	}
	return mqttAuthInfo{
		ClientID:  clientID,
		Username:  username,
		Password:  password,
		Timestamp: timestamp,
	}
}

func mqttMD5Hex(input string) string {
	sum := md5.Sum([]byte(input))
	return hex.EncodeToString(sum[:])
}

func mqttHMACSHA256Hex(secret, content string) string {
	mac := hmac.New(sha256.New, []byte(secret))
	_, _ = mac.Write([]byte(content))
	return hex.EncodeToString(mac.Sum(nil))
}
