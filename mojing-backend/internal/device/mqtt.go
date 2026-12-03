// 文件定位：设备 MQTT 客户端连接、本地 Broker 适配与上行主题订阅处理（internal/device/mqtt.go）。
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
	mqtt "github.com/eclipse/paho.mqtt.golang"
	"github.com/jackc/pgx/v5"
	"log/slog"
	"mojing-backend/internal/dbutil"
	"mojing-backend/internal/httpx"
	"net"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
)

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

func (h *Handler) MQTTPresence(ctx context.Context, req map[string]any, meta RequestMeta) (map[string]any, error) {
	deviceID, err := h.resolveDeviceFromMQTT(ctx, reqString(req, "device_id"), reqString(req, "mqtt_device_key"))
	if err != nil {
		return nil, err
	}
	online := firstText(reqString(req, "online_state"), "online")
	mqtt := firstText(reqString(req, "mqtt_state"), "connected")
	if !inSet(online, "online", "offline", "unknown") || !inSet(mqtt, "connected", "disconnected", "error", "unknown") {
		return nil, httpx.InvalidParameter("DEVICE_STATE_INVALID")
	}
	if err := h.upsertDeviceState(ctx, deviceID, online, mqtt, nil); err != nil {
		return nil, err
	}
	if online == "online" && mqtt == "connected" {
		// 旁路推进配网会话进度：记录 mqtt_online_at（reconfigure 模式会强制刷新为最新上线时间）。
		if markErr := h.markPairingMQTTOnline(ctx, deviceID); markErr != nil {
			slog.WarnContext(ctx, "device.mqtt.mark_pairing_online_failed", "device_id", deviceID, "err", markErr)
		}
	}
	_ = meta
	return map[string]any{"device_id": deviceID, "online_state": online, "mqtt_state": mqtt}, nil
}

// MQTTState 处理设备端上报的全量或增量遥测状态（电量、信号、音量、亮度、色温及固件版本）。
//
// 校验与同步逻辑：
//  1. 校验 online_state/mqtt_state 与百分比指标 [0, 100]；
//  2. 调用 upsertDeviceState 使用 COALESCE 部分更新策略落库（未携带的字段保持原值不被置空）；
//  3. 若同时在线则推进配网会话的 mqtt_online_at；
//  4. 若状态载荷包含 firmware_version / ota_status，同步更新 backend.devices 主表固件字段；
//  5. 返回最新完整的 deviceSnapshot（自动刷新并复用 Redis 缓存）。
func (h *Handler) MQTTState(ctx context.Context, req map[string]any, meta RequestMeta) (map[string]any, error) {
	deviceID, err := h.resolveDeviceFromMQTT(ctx, reqString(req, "device_id"), reqString(req, "mqtt_device_key"))
	if err != nil {
		return nil, err
	}
	online := firstText(reqString(req, "online_state"), "online")
	mqtt := firstText(reqString(req, "mqtt_state"), "connected")
	if !inSet(online, "online", "offline", "unknown") || !inSet(mqtt, "connected", "disconnected", "error", "unknown") {
		return nil, httpx.InvalidParameter("DEVICE_STATE_INVALID")
	}
	values := map[string]*int{}
	for _, key := range []string{"battery_percent", "signal_percent", "volume_percent", "brightness_percent", "color_temp_percent"} {
		if _, ok := req[key]; ok && req[key] != nil {
			v := int(intField(req, key))
			if v < 0 || v > 100 {
				return nil, httpx.InvalidParameter("DEVICE_STATE_INVALID")
			}
			values[key] = &v
		}
	}
	if err := h.upsertDeviceState(ctx, deviceID, online, mqtt, values); err != nil {
		return nil, err
	}
	if online == "online" && mqtt == "connected" {
		if markErr := h.markPairingMQTTOnline(ctx, deviceID); markErr != nil {
			slog.WarnContext(ctx, "device.mqtt.mark_pairing_online_failed", "device_id", deviceID, "err", markErr)
		}
	}
	if err := h.syncFirmwareFromStateReport(ctx, deviceID, req); err != nil {
		return nil, err
	}
	snapshot, err := h.deviceSnapshot(ctx, deviceID)
	if err != nil {
		return nil, err
	}
	_ = meta
	return snapshot, nil
}

// MQTTCommandResponse 处理硬件端回传的指令执行回执（$iot/<key>/user/response）。
// 提取 command_id 并委托给 applyCommandResponse 执行幂等状态机迁移、运行态/拍照/OTA 联动更新。
func (h *Handler) MQTTCommandResponse(ctx context.Context, req map[string]any, meta RequestMeta) (map[string]any, error) {
	commandID := reqString(req, "command_id")
	if commandID == "" {
		return nil, httpx.InvalidParameter("DEVICE_COMMAND_RESPONSE_INVALID")
	}
	resp, err := h.applyCommandResponse(ctx, reqString(req, "mqtt_device_key"), commandID,
		reqString(req, "command"), reqString(req, "status"), reqString(req, "message"),
		mapField(req, "result"), intField(req, "timestamp"))
	if err != nil {
		return nil, err
	}
	_ = meta
	return resp, nil
}

// commandTimeout 将已超过 timeout_at 且仍处于非终态（created/accepted/published/sent/executing）的指令原子标记为 timeout。
//
// 并发安全：通过 SQL WHERE 条件 `status in (...) and timeout_at is not null and timeout_at <= now()` 实现 CAS（Compare-And-Swap），
// 若硬件刚好在最后一刻先提交了 ack_success，本 UPDATE 将不命中任何行，避免覆盖已成功的指令终态。
func (h *Handler) commandTimeout(ctx context.Context, commandID, traceID string) (map[string]any, error) {
	var deviceID, userID, commandName string
	err := h.pool.QueryRow(ctx, `
		update backend.device_commands
		set status='timeout', error_code='DEVICE_COMMAND_TIMEOUT', error_message='command timed out',
		    acked_at=now(), updated_at=now()
		where command_id=$1 and deleted=false
		  and status in ('created','accepted','published','sent','executing')
		  and timeout_at is not null and timeout_at <= now()
		returning device_id::text, coalesce(user_id::text,''), command_name
	`, commandID).Scan(&deviceID, &userID, &commandName)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("DEVICE_COMMAND_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	if commandName == "firmware_update" {
		// 若为 OTA 升级指令超时，同步将设备主表的 ota_status 标记为 timeout。
		if syncErr := h.syncFirmwareCommandTimeout(ctx, deviceID, commandID); syncErr != nil {
			slog.WarnContext(ctx, "device.firmware.timeout_sync_failed", "device_id", deviceID, "command_id", commandID, "err", syncErr)
		}
	}
	if userID != "" {
		return h.commandStatus(ctx, deviceID, commandID)
	}
	_ = traceID
	return map[string]any{"command_id": commandID, "status": "timeout"}, nil
}

// upsertDeviceState 幂等确保 device_state_current 行存在后，更新设备在线状态与可选遥测指标并失效缓存。
//
// 注意：对于未传入的遥测指针（nil），SQL 使用 `coalesce($4, battery_percent)` 保留数据库已有值，
// 防止仅上报在线心跳（MQTTPresence）或部分指标时清空亮度、音量等实时状态。
func (h *Handler) upsertDeviceState(ctx context.Context, deviceID, onlineState, mqttState string, values map[string]*int) error {
	if values == nil {
		values = map[string]*int{}
	}
	if err := h.ensureDeviceState(ctx, deviceID); err != nil {
		return err
	}
	_, err := h.pool.Exec(ctx, `
		update backend.device_state_current
		set online_state=$2, mqtt_state=$3,
		    last_connected_at=case when $2='online' then now() else last_connected_at end,
		    last_message_at=now(), reported_at=now(),
		    battery_percent=coalesce($4,battery_percent),
		    signal_percent=coalesce($5,signal_percent),
		    volume_percent=coalesce($6,volume_percent),
		    brightness_percent=coalesce($7,brightness_percent),
		    color_temp_percent=coalesce($8,color_temp_percent),
		    updated_at=now()
		where device_id=$1 and deleted=false
	`, deviceID, onlineState, mqttState,
		intPtrVal(values["battery_percent"]), intPtrVal(values["signal_percent"]),
		intPtrVal(values["volume_percent"]), intPtrVal(values["brightness_percent"]), intPtrVal(values["color_temp_percent"]))
	if err == nil {
		h.invalidateDeviceCache(ctx, deviceID)
	}
	return err
}

// intPtrVal 将 *int 解引用为 SQL 可绑定参数（nil 对应 SQL NULL，非 nil 对应具体整数值）。
func intPtrVal(v *int) any {
	if v == nil {
		return nil
	}
	return *v
}

// ensureDeviceState 幂等初始化设备在 backend.device_state_current 中的运行时状态行（初始为 unknown/unknown）。
// 使用 INSERT ... SELECT ... WHERE NOT EXISTS 避免并发初始化触发主键/唯一约束报错。
func (h *Handler) ensureDeviceState(ctx context.Context, deviceID string) error {
	_, err := h.pool.Exec(ctx, `
		insert into backend.device_state_current (id, device_id, online_state, mqtt_state)
		select gen_random_uuid(), $1, 'unknown', 'unknown'
		where not exists (
		  select 1 from backend.device_state_current where device_id=$1 and deleted=false
		)
	`, deviceID)
	return err
}

var isoTimePtr = dbutil.ISOTimePtr

func parseDeviceTopic(topic string) (deviceKey, channel string, ok bool) {
	parts := strings.Split(strings.TrimSpace(topic), "/")
	if len(parts) != 4 || parts[0] != "$iot" || parts[2] != "user" {
		return "", "", false
	}
	key := strings.TrimSpace(parts[1])
	ch := strings.TrimSpace(parts[3])
	if key == "" || (ch != "status" && ch != "response") {
		return "", "", false
	}
	return key, ch, true
}

// hasAnyKey 判断 JSON 字典中是否包含任意一个非 nil 的指定字段。
// 用于区分 status 主题上的纯在线心跳/LWT 报文（走 MQTTPresence）与含遥测/固件信息的完整状态报文（走 MQTTState）。
func hasAnyKey(m map[string]any, keys ...string) bool {
	for _, k := range keys {
		if v, ok := m[k]; ok && v != nil {
			return true
		}
	}
	return false
}

// handleInboundMQTTMessage 处理单条入站 MQTT 消息，内建 panic 捕获、JSON 容错解析、10 秒超时边界与智能路由。
func (h *Handler) handleInboundMQTTMessage(ctx context.Context, topic string, raw []byte) {
	// 顶层 panic 防护：任何未预期类型异常或空指针仅记录错误日志并丢弃当前消息，绝不崩溃进程。
	defer func() {
		if r := recover(); r != nil {
			slog.ErrorContext(ctx, "device.mqtt.inbound.panic", "topic", topic, "panic", r)
		}
	}()
	deviceKey, channel, ok := parseDeviceTopic(topic)
	if !ok {
		return
	}
	var payload map[string]any
	if err := json.Unmarshal(raw, &payload); err != nil {
		slog.WarnContext(ctx, "device.mqtt.inbound.invalid_json", "topic", topic, "err", err)
		return
	}
	// 若设备报文体未显式携带 mqtt_device_key，自动从 Topic 第二段补全，减少硬件端载荷冗余。
	if reqString(payload, "mqtt_device_key") == "" {
		payload["mqtt_device_key"] = deviceKey
	}
	// 为每条消息派生独立的 10 秒处理超时上下文，防止慢 SQL 长期占满工作池。
	msgCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()

	var err error
	switch channel {
	case "status":
		// 状态分流：包含任意遥测百分比或固件版本号则走完整的 MQTTState，否则走轻量的 MQTTPresence。
		if hasAnyKey(payload,
			"battery_percent", "signal_percent", "volume_percent",
			"brightness_percent", "color_temp_percent",
			"firmware_version", "current_firmware_version",
		) {
			_, err = h.MQTTState(msgCtx, payload, RequestMeta{})
		} else {
			_, err = h.MQTTPresence(msgCtx, payload, RequestMeta{})
		}
	case "response":
		_, err = h.MQTTCommandResponse(msgCtx, payload, RequestMeta{})
	}
	if err != nil {
		slog.WarnContext(ctx, "device.mqtt.inbound.handle_failed", "topic", topic, "channel", channel, "device_key", deviceKey, "err", err)
	}
}

type inboundMQTTJob struct {
	topic string
	body  []byte
}

// StartMQTTSubscriber 在启用 MOJING_MQTT_PROVIDER=local 时启动本地 MQTT 订阅循环，
// 持续监听 $iot/+/user/status 与 $iot/+/user/response（QoS 1），同步设备在线态、遥测与指令 ACK，
// 直到 ctx 被取消时执行优雅断开（等待在途消息处理完成后返回 nil）。
func (h *Handler) StartMQTTSubscriber(ctx context.Context) error {
	cfg, ok := loadLocalMQTTPublisherConfig()
	if !ok {
		return nil
	}
	// 订阅端使用与发布端不同的默认 ClientID（mojing-backend-sub-<pid>），避免同一进程两个客户端互踢下线。
	clientID := dbutil.FirstText(
		strings.TrimSpace(os.Getenv("MOJING_MQTT_SUB_CLIENT_ID")),
		fmt.Sprintf("mojing-backend-sub-%d", os.Getpid()),
	)
	opts := mqtt.NewClientOptions().
		AddBroker(cfg.BrokerURL).
		SetClientID(clientID).
		SetAutoReconnect(true).
		SetConnectRetry(true).
		SetConnectRetryInterval(3 * time.Second).
		SetOrderMatters(false). // 允许并发分发回调，避免单条慢消息阻塞后续所有消息读取
		SetConnectTimeout(cfg.ConnectTimeout)
	if cfg.Username != "" {
		opts.SetUsername(cfg.Username)
		opts.SetPassword(cfg.Password)
	}
	const workerCount = 32
	jobs := make(chan inboundMQTTJob)
	var wg sync.WaitGroup
	for range workerCount {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for {
				select {
				case <-ctx.Done():
					return
				case job := <-jobs:
					h.handleInboundMQTTMessage(ctx, job.topic, job.body)
				}
			}
		}()
	}

	opts.SetOnConnectHandler(func(c mqtt.Client) {
		shareGroup := strings.TrimSpace(os.Getenv("MOJING_MQTT_SHARED_GROUP"))
		var filters map[string]byte
		if shareGroup != "" && !strings.EqualFold(shareGroup, "none") && !strings.EqualFold(shareGroup, "off") {
			// EMQX 等支持 MQTT 3.1.1 共享订阅的 Broker 可通过 MOJING_MQTT_SHARED_GROUP 显式开启 $share/ 负载均衡。
			filters = map[string]byte{
				fmt.Sprintf("$share/%s/$iot/+/user/status", shareGroup):   1,
				fmt.Sprintf("$share/%s/$iot/+/user/response", shareGroup): 1,
			}
		} else {
			// 标准 MQTT 3.1.1（含本地 Mosquitto）不解析 $share/ 前缀，必须直接订阅标准通配主题。
			filters = map[string]byte{
				"$iot/+/user/status":   1,
				"$iot/+/user/response": 1,
			}
		}
		// 每次连接（含断线自动重连）成功后重新下发 QoS 1 订阅，保证 CleanSession=true 下的订阅可靠性。
		token := c.SubscribeMultiple(filters, func(_ mqtt.Client, m mqtt.Message) {
			topic := m.Topic()
			// 深拷贝 Payload 字节切片，防止底层网络缓冲区复用导致异步工作协程读取到脏数据。
			body := append([]byte(nil), m.Payload()...)
			select {
			case jobs <- inboundMQTTJob{topic: topic, body: body}:
			case <-ctx.Done():
			}
		})
		if !token.WaitTimeout(5 * time.Second) {
			slog.WarnContext(ctx, "device.mqtt.subscribe_timeout", "broker", cfg.BrokerURL)
			return
		}
		if token.Error() != nil {
			slog.WarnContext(ctx, "device.mqtt.subscribe_failed", "err", token.Error())
			return
		}
		slog.InfoContext(ctx, "device.mqtt.subscribed", "broker", cfg.BrokerURL, "client_id", clientID)
	})
	opts.SetConnectionLostHandler(func(_ mqtt.Client, err error) {
		slog.WarnContext(ctx, "device.mqtt.connection_lost", "err", err)
	})

	client := mqtt.NewClient(opts)
	token := client.Connect()
	if !token.WaitTimeout(cfg.ConnectTimeout) {
		return fmt.Errorf("local mqtt subscriber connect timed out")
	}
	if token.Error() != nil {
		return token.Error()
	}

	// 阻塞等待服务优雅退出信号，先断开 MQTT 会话，再等待在途处理协程退出。
	<-ctx.Done()
	client.Disconnect(250)
	wg.Wait()
	return nil
}
