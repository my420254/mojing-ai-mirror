// 文件定位：AI 智能体（mojing_agent）同步式设备控制指令桥接（internal/device/agent_command.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 供 Python mojing_agent 工具（POST /internal/agent/device-commands）同步控制硬件并等待执行结果：
//   - 对白名单内的硬件控制指令（音量/灯光/待机/拍照/退房）执行参数补全与校验；
//   - 在发布前等待 2 秒缓冲延迟（waitAgentMQTTPublishDelay），确保智能体正在播报的 TTS/RTC 时序稳定；
//   - 通过 100ms 轮询等待硬件返回 MQTT ACK（对 capture_photo 还需等待 result_ready 且 photo_url 非空），
//     并在超过指令 timeout_at 时主动触发 commandTimeout 收口。
package device

import (
	"context"
	"errors"
	"fmt"
	"io"
	"mojing-backend/internal/dbutil"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

// agentMQTTPublishDelay 定义智能体指令下发到 MQTT Broker 前的防抢话/时序稳定延迟（2 秒）。
const agentMQTTPublishDelay = 2 * time.Second

// agentCommandReq 描述 mojing_agent 调用 /internal/agent/device-commands 的请求体。
type agentCommandReq struct {
	DeviceID      string         `json:"device_id"`      // 目标设备 UUID（与 device_code 二选一）
	Command       string         `json:"command"`        // 指令名称，须命中 isAgentDeviceCommand 白名单
	CommandID     string         `json:"command_id"`     // 可选的幂等指令 ID，未传时由服务端自动生成
	Params        map[string]any `json:"params"`         // 指令参数映射
	TraceID       string         `json:"trace_id"`       // 智能体侧透传的分布式追踪 ID
	DeviceCode    string         `json:"device_code"`    // 可选的设备短码（如 MJXXXXXXXX）
	OriginChannel string         `json:"origin_channel"` // 可选调用来源通道（"app"=小程序免 2s TTS 防抢话等待，"device"/空=硬件语音保持 2s）
}

// RegisterAgent 将智能体内部控制接口挂载到 /internal/agent 路由组。
func (h *Handler) RegisterAgent(g *gin.RouterGroup) {
	g.POST("/device-commands", h.agentDeviceCommand)
}

// agentDeviceCommand 处理来自 mojing_agent 的设备指令 HTTP 请求。
// 关键并发保护：使用 context.WithoutCancel(c.Request.Context()) 派生 20 秒执行超时上下文，
// 防止因智能体 HTTP 客户端短超时提前断开而中断正在等待硬件回执与超时收口的状态机流程。
func (h *Handler) agentDeviceCommand(c *gin.Context) {
	var req agentCommandReq
	if err := c.ShouldBindJSON(&req); err != nil && !errors.Is(err, io.EOF) {
		httpx.JSON(c, nil, httpx.BindError(err))
		return
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(c.Request.Context()), 20*time.Second)
	defer cancel()
	traceID := dbutil.FirstText(strings.TrimSpace(req.TraceID), platform.TraceID(c.Request.Context()))
	data, err := h.agentDeviceCommandWork(ctx, req, traceID)
	httpx.JSON(c, data, err)
}

// agentDeviceCommandWork 执行完整的智能体指令解析、属主校验、参数补全、延迟发布与同步等待 ACK 流程。
func (h *Handler) agentDeviceCommandWork(ctx context.Context, req agentCommandReq, traceID string) (gin.H, error) {
	command := strings.TrimSpace(req.Command)
	if !isAgentDeviceCommand(command) {
		return nil, httpx.InvalidParameter("AGENT_COMMAND_UNSUPPORTED")
	}
	deviceID := strings.TrimSpace(req.DeviceID)
	if deviceID == "" {
		var err error
		deviceID, err = h.resolveDeviceID(ctx, "", strings.TrimSpace(req.DeviceCode))
		if err != nil {
			return nil, err
		}
	}
	if err := h.ensureDeviceExists(ctx, deviceID); err != nil {
		return nil, err
	}
	params, err := h.prepareAgentCommandParams(ctx, deviceID, command, req.Params)
	if err != nil {
		return nil, err
	}
	// 智能体仅允许操作当前已被真实用户绑定的设备。
	owner, err := h.ActiveBindingOwner(ctx, deviceID)
	if err != nil {
		return nil, err
	}
	if owner == "" {
		return nil, httpx.NotAuthorized("DEVICE_NOT_BOUND")
	}
	if err := h.ensureAgentDeviceNotOffline(ctx, deviceID); err != nil {
		return nil, err
	}
	commandID := strings.TrimSpace(req.CommandID)
	if commandID == "" {
		commandID = fmt.Sprintf("cmd_%s_%d_%s", auth.HashSecret(deviceID)[:12], time.Now().UnixMilli(), randomToken()[:8])
	}
	if shouldDelayAgentMQTTPublish(req.OriginChannel) {
		if err := waitAgentMQTTPublishDelay(ctx); err != nil {
			return nil, err
		}
	}
	rec, err := h.createCommand(ctx, commandID, deviceID, owner, "agent", command, params, traceID, true)
	if err != nil {
		// 若下发报错但数据库已落盘为 publish_failed，则作为结构化终态结果返回给 Agent，方便 LLM 准确告知用户原因。
		if status, statusErr := h.commandStatus(ctx, deviceID, commandID); statusErr == nil {
			if st, _ := status["status"].(string); st == "publish_failed" {
				return status, nil
			}
		}
		return nil, err
	}
	return h.waitAgentCommandResult(ctx, deviceID, rec.CommandID, command, traceID)
}

// isAgentDeviceCommand 限制智能体可触发的控制指令白名单（禁止 firmware_update、user_unbind 等高危指令）。
func isAgentDeviceCommand(command string) bool {
	switch strings.TrimSpace(command) {
	case "volume_up", "volume_down", "volume_set",
		"light_brightness_up", "light_brightness_down", "light_brightness_set",
		"light_color_temp", "light_preset_mode", "set_idle_timeout", "capture_photo", "leaveRoom":
		return true
	default:
		return false
	}
}

// prepareAgentCommandParams 拷贝并自动补全特定指令的默认参数，随后执行 validateCommand 全量校验：
//   - capture_photo: 若未指定清晰度 quality，默认设为 "medium"；
//   - leaveRoom: 若未传 room_id，自动从 device_rtc_rooms 查询该设备最近一条 active 房间；若未传 reason，默认设为 "agent_user_request"。
func (h *Handler) prepareAgentCommandParams(ctx context.Context, deviceID, command string, input map[string]any) (map[string]any, error) {
	params := map[string]any{}
	for k, v := range input {
		params[k] = v
	}
	if command == "capture_photo" {
		if q, _ := params["quality"].(string); strings.TrimSpace(q) == "" {
			params["quality"] = "medium"
		}
	}
	if command == "leaveRoom" {
		roomID, _ := params["room_id"].(string)
		roomID = strings.TrimSpace(roomID)
		if roomID == "" {
			err := h.pool.QueryRow(ctx, `
				select room_id from backend.device_rtc_rooms
				where device_id=$1 and room_status='active' and deleted=false
				order by created_at desc limit 1
			`, deviceID).Scan(&roomID)
			if errors.Is(err, pgx.ErrNoRows) {
				return nil, httpx.NotFound("RTC_ACTIVE_ROOM_NOT_FOUND")
			}
			if err != nil {
				return nil, err
			}
		}
		params["room_id"] = roomID
		if r, _ := params["reason"].(string); strings.TrimSpace(r) == "" {
			params["reason"] = "agent_user_request"
		}
	}
	return params, validateCommand(command, params)
}

// shouldDelayAgentMQTTPublish 判断是否需要 2 秒硬件 TTS 防抢话缓冲：
// 小程序远程控制（origin_channel="app"）无镜面语音播报抢话问题，直接免等待即时下发 MQTT。
func shouldDelayAgentMQTTPublish(originChannel string) bool {
	return !strings.EqualFold(strings.TrimSpace(originChannel), "app")
}

// ensureAgentDeviceNotOffline 当设备在 device_state_current 中明确标记为 offline 或 disconnected 时立即快失败，
// 避免在已知离线设备上空等 15 秒 MQTT ACK 超时。
func (h *Handler) ensureAgentDeviceNotOffline(ctx context.Context, deviceID string) error {
	if h.pool == nil {
		return nil
	}
	var onlineState, mqttState string
	err := h.pool.QueryRow(ctx, `
		select coalesce(online_state, 'unknown'), coalesce(mqtt_state, 'unknown')
		from backend.device_state_current
		where device_id=$1 and deleted=false
		limit 1
	`, deviceID).Scan(&onlineState, &mqttState)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil
	}
	if err != nil {
		return err
	}
	if strings.EqualFold(onlineState, "offline") || strings.EqualFold(mqttState, "disconnected") {
		return httpx.Business("DEVICE_OFFLINE")
	}
	return nil
}

// waitAgentMQTTPublishDelay 等待固定的发布缓冲延迟（支持响应 ctx.Done() 提前取消并释放 Timer）。
func waitAgentMQTTPublishDelay(ctx context.Context) error {
	if agentMQTTPublishDelay <= 0 {
		return nil
	}
	timer := time.NewTimer(agentMQTTPublishDelay)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

// waitAgentCommandResult 以 100ms 为周期轮询数据库中的指令执行状态，直到进入终态或超出 timeout_at。
//
// 特殊放行条件：
//   - 对于 capture_photo，即使 status 已成为 ack_success，仍需等待 result_ready=true 且 photo_url 非空才返回，
//     确保 Agent 拿到可直接访问或用于多模态识图的照片地址；
//   - 到达 deadline 后尝试调用 commandTimeout 执行 CAS 超时标记；若并发时刻刚好收到硬件回执导致 CAS 未命中，
//     会回查一次 latest 状态以避免误报超时错误。
func (h *Handler) waitAgentCommandResult(ctx context.Context, deviceID, commandID, command, traceID string) (gin.H, error) {
	var deadline time.Time
	err := h.pool.QueryRow(ctx, `
		select timeout_at
		from backend.device_commands
		where command_id=$1 and device_id=$2 and source='agent' and deleted=false
	`, commandID, deviceID).Scan(&deadline)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("AGENT_DEVICE_COMMAND_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	if deadline.IsZero() {
		deadline = time.Now().Add(15 * time.Second)
	}
	interval := 150 * time.Millisecond
	const maxInterval = 1 * time.Second
	timer := time.NewTimer(interval)
	defer timer.Stop()
	for {
		waitCh, unsubscribe := h.subscribeCommand(commandID)
		result, err := h.commandStatus(ctx, deviceID, commandID)
		if err != nil {
			unsubscribe()
			return nil, err
		}
		status, _ := result["status"].(string)
		switch status {
		case "ack_success":
			ready, _ := result["result_ready"].(bool)
			photoURL, _ := result["photo_url"].(string)
			if command != "capture_photo" || (ready && strings.TrimSpace(photoURL) != "") {
				unsubscribe()
				return result, nil
			}
		case "ack_failed", "timeout", "publish_failed":
			unsubscribe()
			return result, nil
		}
		if !time.Now().Before(deadline) {
			unsubscribe()
			_, timeoutErr := h.commandTimeout(ctx, commandID, traceID)
			if timeoutErr != nil {
				// 并发容错：commandTimeout 返回 NotFound 往往意味着硬件刚巧在此时提交了 ack，复查最新终态。
				latest, latestErr := h.commandStatus(ctx, deviceID, commandID)
				if latestErr != nil {
					return nil, timeoutErr
				}
				if st, _ := latest["status"].(string); inSet(st, "ack_success", "ack_failed", "timeout", "publish_failed") {
					return latest, nil
				}
				return nil, timeoutErr
			}
			return h.commandStatus(ctx, deviceID, commandID)
		}
		ok := waitCommandTick(ctx, waitCh, timer, &interval, maxInterval)
		unsubscribe()
		if !ok {
			return nil, ctx.Err()
		}
	}
}
