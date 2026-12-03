// 文件定位：设备运行时状态与 Redis Cache-Aside 快照读取（internal/device/status.go）。
package device

import (
	"context"
	"errors"
	"github.com/gin-gonic/gin"
	"github.com/jackc/pgerrcode"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
	"io"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/cache"
	"mojing-backend/internal/dbutil"
	"mojing-backend/internal/httpx"
	"strconv"
	"strings"
	"sync"
	"time"
)

type Handler struct {
	pool            *pgxpool.Pool
	cache           *cache.Store
	capturePreparer CaptureUploadPreparer
	cmdWaitMu       sync.Mutex
	cmdWaitCh       map[string][]chan struct{}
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
	return dbutil.FirstText(scalar(r.DeviceID), scalar(r.DeviceIDAlt))
}

func (r StatusRequest) code() string {
	return dbutil.FirstText(r.DeviceCode, r.DeviceCodeAl)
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

var isoTime = dbutil.ISOTimePtr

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

func (h *Handler) deviceSnapshot(ctx context.Context, deviceID string) (map[string]any, error) {
	return cache.GetOrLoadJSON[map[string]any](
		ctx,
		h.cache,
		"device_snapshot",
		deviceSnapshotCacheKey(deviceID),
		30*time.Second,
		5*time.Second,
		func(loadCtx context.Context) (map[string]any, error) {
			var code, typ, life, name, fw, online, mqtt string
			var lastConn, lastMsg *time.Time
			var batt, sig, vol, bri, ct *int
			// 左连接 device_state_current：即使设备刚注册尚未上报过心跳/状态，
			// 也能通过 coalesce 兜底返回 online_state='unknown'、mqtt_state='unknown'。
			err := h.pool.QueryRow(loadCtx, `
		select d.device_code, d.device_type, d.lifecycle_status, coalesce(d.display_name,''),
		       coalesce(d.current_firmware_version,''),
		       coalesce(st.online_state,'unknown'), coalesce(st.mqtt_state,'unknown'),
		       st.last_connected_at, st.last_message_at,
		       st.battery_percent, st.signal_percent, st.volume_percent, st.brightness_percent, st.color_temp_percent
		from backend.devices d
		left join backend.device_state_current st on st.device_id=d.id and st.deleted=false
		where d.id=$1 and d.deleted=false
	`, deviceID).Scan(&code, &typ, &life, &name, &fw, &online, &mqtt, &lastConn, &lastMsg, &batt, &sig, &vol, &bri, &ct)
			if errors.Is(err, pgx.ErrNoRows) {
				// 触发 IsNotFound 判断，进而写入缓存空哨兵以防缓存穿透。
				return nil, httpx.NotFound("DEVICE_NOT_FOUND")
			}
			if err != nil {
				return nil, err
			}
			// 组装统一硬件状态快照响应；可空指针字段通过 nilInt/isoTimePtr 保持 JSON null 语义。
			return map[string]any{
				"device_id": deviceID, "device_code": code, "device_type": typ,
				"display_name": name, "lifecycle_state": life, "firmware": fw,
				"runtime": map[string]any{
					"online_state": online, "mqtt_state": mqtt,
					"last_connected_at": isoTimePtr(lastConn), "last_message_at": isoTimePtr(lastMsg),
					"battery_percent": nilInt(batt), "signal_percent": nilInt(sig),
					"volume_percent": nilInt(vol), "brightness_percent": nilInt(bri),
					"color_temp_percent": nilInt(ct),
				},
			}, nil
		},
		httpx.IsNotFound,
		func() error { return httpx.NotFound("DEVICE_NOT_FOUND") },
	)
}

// nilInt 将 *int 安全拆箱为 any：指针为 nil 时返回无类型 nil（序列化为 JSON null），否则返回具体整型值。
func nilInt(v *int) any {
	if v == nil {
		return nil
	}
	return *v
}
