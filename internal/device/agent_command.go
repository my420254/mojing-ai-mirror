package device

import (
	"context"
	"errors"
	"fmt"
	"io"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

const agentMQTTPublishDelay = 2 * time.Second

type agentCommandReq struct {
	DeviceID   string         `json:"device_id"`
	Command    string         `json:"command"`
	CommandID  string         `json:"command_id"`
	Params     map[string]any `json:"params"`
	TraceID    string         `json:"trace_id"`
	DeviceCode string         `json:"device_code"`
}

// RegisterAgent mounts /internal/agent/device-commands.
func (h *Handler) RegisterAgent(g *gin.RouterGroup) {
	g.POST("/device-commands", h.agentDeviceCommand)
}

func (h *Handler) agentDeviceCommand(c *gin.Context) {
	var req agentCommandReq
	if err := c.ShouldBindJSON(&req); err != nil && !errors.Is(err, io.EOF) {
		httpx.JSON(c, nil, httpx.BindError(err))
		return
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(c.Request.Context()), 20*time.Second)
	defer cancel()
	traceID := firstNonEmpty(strings.TrimSpace(req.TraceID), platform.TraceID(c.Request.Context()))
	data, err := h.agentDeviceCommandWork(ctx, req, traceID)
	httpx.JSON(c, data, err)
}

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
	owner, err := h.ActiveBindingOwner(ctx, deviceID)
	if err != nil {
		return nil, err
	}
	if owner == "" {
		return nil, httpx.NotAuthorized("DEVICE_NOT_BOUND")
	}
	commandID := strings.TrimSpace(req.CommandID)
	if commandID == "" {
		commandID = fmt.Sprintf("cmd_%s_%d_%s", auth.HashSecret(deviceID)[:12], time.Now().UnixMilli(), randomToken()[:8])
	}
	if err := waitAgentMQTTPublishDelay(ctx); err != nil {
		return nil, err
	}
	rec, err := h.createCommand(ctx, commandID, deviceID, owner, "agent", command, params, traceID, true)
	if err != nil {
		if status, statusErr := h.commandStatus(ctx, deviceID, commandID); statusErr == nil {
			if st, _ := status["status"].(string); st == "publish_failed" {
				return status, nil
			}
		}
		return nil, err
	}
	return h.waitAgentCommandResult(ctx, deviceID, rec.CommandID, command, traceID)
}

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
	ticker := time.NewTicker(100 * time.Millisecond)
	defer ticker.Stop()
	for {
		result, err := h.commandStatus(ctx, deviceID, commandID)
		if err != nil {
			return nil, err
		}
		status, _ := result["status"].(string)
		switch status {
		case "ack_success":
			ready, _ := result["result_ready"].(bool)
			photoURL, _ := result["photo_url"].(string)
			if command != "capture_photo" || (ready && strings.TrimSpace(photoURL) != "") {
				return result, nil
			}
		case "ack_failed", "timeout", "publish_failed":
			return result, nil
		}
		if !time.Now().Before(deadline) {
			_, timeoutErr := h.commandTimeout(ctx, commandID, traceID)
			if timeoutErr != nil {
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
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-ticker.C:
		}
	}
}
