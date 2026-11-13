package device

import (
	"context"

	"github.com/gin-gonic/gin"
)

// EnsureBound reports whether the user has an active binding to the device.
func (h *Handler) EnsureBound(ctx context.Context, userID, deviceID string) error {
	return h.ensureBound(ctx, userID, deviceID)
}

// CreateCommandResult is the app-facing command answer HotGo returns from firmware OTA.
type CreateCommandResult struct {
	CommandID string
	Status    string
	Downlink  map[string]any
}

// CreateCommand records and optionally publishes a device command.
func (h *Handler) CreateCommand(ctx context.Context, requestedCommandID, deviceID, userID, source, command string, params map[string]any, traceID string, markSent bool) (*CreateCommandResult, error) {
	rec, err := h.createCommand(ctx, requestedCommandID, deviceID, userID, source, command, params, traceID, markSent)
	if err != nil {
		return nil, err
	}
	return &CreateCommandResult{
		CommandID: rec.CommandID,
		Status:    "accepted",
		Downlink: map[string]any{
			"topic":   rec.MQTTTopic,
			"qos":     rec.MQTTQOS,
			"payload": rec.Downlink,
		},
	}, nil
}

// AppCommandResponse shapes a CreateCommandResult for httpx.AppJSON.
func AppCommandResponse(rec *CreateCommandResult) gin.H {
	return gin.H{
		"command_id": rec.CommandID,
		"status":     rec.Status,
		"downlink":   rec.Downlink,
	}
}
