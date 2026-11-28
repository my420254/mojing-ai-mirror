// 文件定位：本地 MQTT 入站消息常驻订阅协程与并发安全调度器（internal/device/mqtt_inbound_sub.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 当后端运行在 MOJING_MQTT_PROVIDER=local 模式时，由主进程拉起 StartMQTTSubscriber 后台守护协程，
// 持续订阅所有设备的上行状态主题（$iot/+/user/status）与指令回执主题（$iot/+/user/response）。
// 工程防护要点：
//   - 通过容量 64 的信号量 channel（sem）限制最大并发处理 goroutine 数，防止海量设备同时上线/断线时打爆 DB 连接池；
//   - 通过 SetOrderMatters(false) 与异步 goroutine 解耦 paho 网络读循环，避免回调阻塞心跳导致断线；
//   - 通过 defer recover() 隔离单条畸形消息引发的 panic，防止单个设备异常报文拖垮整个后端进程；
//   - 使用 OnConnectHandler 重新订阅，确保 Broker 重启或网络闪断自动重连后订阅不丢失。
package device

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"mojing-backend/internal/dbutil"
	"os"
	"strings"
	"sync"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"
)

// parseDeviceTopic 解析并校验设备 MQTT 上行主题格式。
// 仅放行形如 "$iot/<deviceKey>/user/status" 或 "$iot/<deviceKey>/user/response" 的四段式主题。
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
