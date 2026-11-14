// Package device ports HotGo's AgentDeviceStatus. SQL and response fields are
// kept identical to internal/logic/mojing/device/device.go so mojing_agent's
// device_status tool needs no change.
package device

import (
	"context"
	"errors"
	"io"
	"strconv"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgerrcode"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/cache"
	"mojing-backend/internal/httpx"
)

type Handler struct {
	pool            *pgxpool.Pool
	cache           *cache.Store
	capturePreparer CaptureUploadPreparer
}

func NewHandler(pool *pgxpool.Pool) *Handler {
	return &Handler{pool: pool}
}

// WithCache attaches Redis cache-aside storage and distributed locks.
func (h *Handler) WithCache(c *cache.Store) *Handler {
	h.cache = c
	return h
}

// WithCapturePreparer attaches media upload preparation for capture_photo commands.
func (h *Handler) WithCapturePreparer(p CaptureUploadPreparer) *Handler {
	h.capturePreparer = p
	return h
}

func deviceStatusCacheKey(deviceID string) string   { return "device:status:" + deviceID }
func deviceSnapshotCacheKey(deviceID string) string { return "device:snapshot:" + deviceID }

func (h *Handler) invalidateDeviceCache(ctx context.Context, deviceID string) {
	if h.cache != nil && deviceID != "" {
		h.cache.Delete(ctx, deviceStatusCacheKey(deviceID), deviceSnapshotCacheKey(deviceID))
	}
}

func (h *Handler) invalidateUserCache(ctx context.Context, userID string) {
	if h.cache != nil && userID != "" {
		h.cache.Delete(ctx, auth.UserCacheKey(userID))
	}
}

// StatusRequest accepts both the agent's camelCase and backend snake_case.
type StatusRequest struct {
	DeviceID     any    `json:"device_id"`
	DeviceIDAlt  any    `json:"deviceId"`
	DeviceCode   string `json:"device_code"`
	DeviceCodeAl string `json:"deviceCode"`
	Field        string `json:"field"`
}

func (r StatusRequest) id() string {
	return firstNonEmpty(scalar(r.DeviceID), scalar(r.DeviceIDAlt))
}

func (r StatusRequest) code() string {
	return firstNonEmpty(r.DeviceCode, r.DeviceCodeAl)
}

func (h *Handler) Status(c *gin.Context) {
	var req StatusRequest
	if err := c.ShouldBindJSON(&req); err != nil && !errors.Is(err, io.EOF) {
		httpx.AgentJSON(c, nil, httpx.InvalidParameter("DEVICE_STATUS_BODY_INVALID"))
		return
	}
	data, err := h.status(c.Request.Context(), req)
	httpx.AgentJSON(c, data, err)
}

type statusRow struct {
	DeviceCode    string
	DisplayName   string
	Firmware      string
	OnlineState   string
	MQTTState     string
	LastConnected *time.Time
	LastMessage   *time.Time
	Battery       *int
	Signal        *int
	Volume        *int
	Brightness    *int
	ColorTemp     *int
}

func (h *Handler) status(ctx context.Context, req StatusRequest) (gin.H, error) {
	deviceID, err := h.resolveDeviceID(ctx, req.id(), req.code())
	if err != nil {
		return nil, err
	}
	allFields, err := cache.GetOrLoadJSON[gin.H](
		ctx,
		h.cache,
		"device_status",
		deviceStatusCacheKey(deviceID),
		30*time.Second,
		5*time.Second,
		func(loadCtx context.Context) (gin.H, error) {
			var row statusRow
			qErr := h.pool.QueryRow(loadCtx, `
		select d.device_code,
		       coalesce(d.display_name, ''),
		       coalesce(d.current_firmware_version, ''),
		       coalesce(st.online_state, 'unknown'),
		       coalesce(st.mqtt_state, 'unknown'),
		       st.last_connected_at, st.last_message_at,
		       st.battery_percent, st.signal_percent, st.volume_percent,
		       st.brightness_percent, st.color_temp_percent
		from backend.devices d
		left join backend.device_state_current st on st.device_id = d.id and st.deleted = false
		where d.id = $1 and d.deleted = false
	`, deviceID).Scan(
				&row.DeviceCode, &row.DisplayName, &row.Firmware, &row.OnlineState, &row.MQTTState,
				&row.LastConnected, &row.LastMessage, &row.Battery, &row.Signal, &row.Volume,
				&row.Brightness, &row.ColorTemp,
			)
			if qErr != nil {
				return nil, queryError(qErr)
			}
			return row.fields(), nil
		},
		httpx.IsNotFound,
		func() error { return httpx.NotFound("DEVICE_NOT_FOUND") },
	)
	if err != nil {
		return nil, err
	}
	if field := strings.TrimSpace(req.Field); field != "" {
		value, ok := allFields[field]
		if !ok {
			return nil, httpx.InvalidParameter("DEVICE_STATUS_UNSUPPORTED_FIELD")
		}
		return gin.H{"fieldValue": value}, nil
	}
	return gin.H{"allFields": allFields}, nil
}

func (h *Handler) resolveDeviceID(ctx context.Context, deviceID, deviceCode string) (string, error) {
	if deviceID != "" {
		var exists bool
		err := h.pool.QueryRow(ctx,
			`select exists(select 1 from backend.devices where id = $1 and deleted = false)`, deviceID,
		).Scan(&exists)
		if err != nil {
			return "", queryError(err)
		}
		if !exists {
			return "", httpx.NotFound("DEVICE_NOT_FOUND")
		}
		return deviceID, nil
	}
	if deviceCode == "" {
		return "", httpx.NotFound("DEVICE_NOT_FOUND")
	}
	var id string
	err := h.pool.QueryRow(ctx,
		`select id::text from backend.devices where device_code = $1 and deleted = false`, deviceCode,
	).Scan(&id)
	if err != nil {
		return "", queryError(err)
	}
	return id, nil
}

func (row statusRow) fields() gin.H {
	name := row.DisplayName
	if name == "" {
		name = row.DeviceCode
	}
	return gin.H{
		"battery_level":          row.Battery,
		"signal_strength":        row.Signal,
		"status":                 boolInt(strings.EqualFold(row.OnlineState, "online")),
		"mqtt_status":            boolInt(strings.EqualFold(row.MQTTState, "connected")),
		"firmware_version":       row.Firmware,
		"device_name":            name,
		"current_volume":         row.Volume,
		"current_brightness":     row.Brightness,
		"color_temp_percentage":  row.ColorTemp,
		"last_connect_time":      isoTime(row.LastConnected),
		"last_mqtt_message_time": isoTime(row.LastMessage),
	}
}

func queryError(err error) error {
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.NotFound("DEVICE_NOT_FOUND")
	}
	var pgErr *pgconn.PgError
	if errors.As(err, &pgErr) && pgErr.Code == pgerrcode.InvalidTextRepresentation {
		return httpx.NotFound("DEVICE_NOT_FOUND")
	}
	return err
}

func boolInt(ok bool) int {
	if ok {
		return 1
	}
	return 0
}

func isoTime(t *time.Time) any {
	if t == nil || t.IsZero() {
		return nil
	}
	return t.Format(time.RFC3339Nano)
}

func scalar(v any) string {
	switch typed := v.(type) {
	case string:
		return strings.TrimSpace(typed)
	case float64:
		return strconv.FormatFloat(typed, 'f', -1, 64)
	default:
		return ""
	}
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}
