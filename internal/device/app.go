package device

import (
	"context"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
)

// RegisterApp mounts the mini-program device routes on an authenticated group.
func (h *Handler) RegisterApp(g *gin.RouterGroup) {
	g.GET("/devices/my", h.myDevices)
	g.POST("/devices/:device_id/default", h.setDefault)
	g.GET("/devices/:device_id/snapshot", h.snapshot)
	g.POST("/devices/:device_id/bind", h.bindDevice)
	g.DELETE("/devices/:device_id/bind", h.unbindDevice)
	g.POST("/devices/:device_id/commands", h.createDeviceCommand)
	g.GET("/devices/:device_id/commands/:command_id", h.getDeviceCommand)

	g.POST("/device-pairing/sessions", h.createPairingSession)
	g.GET("/device-pairing/sessions/:pairing_session_id", h.pairingSessionStatus)
	g.POST("/device-pairing/sessions/:pairing_session_id/wifi-sent", h.confirmPairingWiFiSent)
	g.POST("/device-pairing/sessions/:pairing_session_id/cancel", h.cancelPairingSession)
}

func (h *Handler) myDevices(c *gin.Context) {
	user := auth.Current(c)
	rows, err := h.pool.Query(c.Request.Context(), `
		select d.id::text, d.device_code, coalesce(d.device_sn,''), d.device_type,
		       coalesce(d.display_name,''), d.lifecycle_status,
		       coalesce(d.current_firmware_version,''), b.is_primary, b.bound_at,
		       coalesce(st.online_state,'unknown'), coalesce(st.mqtt_state,'unknown'),
		       st.last_connected_at, st.last_message_at,
		       st.battery_percent, st.signal_percent, st.volume_percent, st.brightness_percent, st.color_temp_percent
		from backend.user_device_bindings b
		join backend.devices d on d.id = b.device_id and d.deleted = false
		left join backend.device_state_current st on st.device_id = d.id and st.deleted = false
		where b.user_id = $1 and b.status = 'active' and b.deleted = false
		order by b.is_primary desc, b.bound_at desc`, user.UserID)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	defer rows.Close()
	devices := make([]gin.H, 0)
	for rows.Next() {
		var (
			id, code, sn, typ, name, life, fw, online, mqtt string
			primary                                         bool
			boundAt                                         time.Time
			lastConn, lastMsg                               *time.Time
			batt, sig, vol, bri, ct                         *int
		)
		if err := rows.Scan(&id, &code, &sn, &typ, &name, &life, &fw, &primary, &boundAt,
			&online, &mqtt, &lastConn, &lastMsg, &batt, &sig, &vol, &bri, &ct); err != nil {
			httpx.AppJSON(c, nil, err)
			return
		}
		devices = append(devices, gin.H{
			"device_id": id, "device_code": code, "device_sn": sn, "device_type": typ,
			"display_name": name, "lifecycle_state": life, "firmware_version": fw,
			"is_primary": primary, "bound_at": boundAt.UTC().Format(time.RFC3339Nano),
			"online_state": online, "mqtt_state": mqtt,
			"last_connected_at": isoPtr(lastConn), "last_message_at": isoPtr(lastMsg),
			"battery_percent": batt, "signal_percent": sig, "volume_percent": vol,
			"brightness_percent": bri, "color_temp_percent": ct,
		})
	}
	httpx.AppJSON(c, gin.H{"devices": devices}, rows.Err())
}

func (h *Handler) setDefault(c *gin.Context) {
	deviceID := c.Param("device_id")
	user := auth.Current(c)
	ctx := c.Request.Context()
	if err := h.ensureBound(ctx, user.UserID, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	tx, err := h.pool.Begin(ctx)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	defer tx.Rollback(ctx)
	if _, err := tx.Exec(ctx, `update backend.user_device_bindings set is_primary = false, updated_at = now() where user_id = $1 and status = 'active' and deleted = false`, user.UserID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if _, err := tx.Exec(ctx, `update backend.user_device_bindings set is_primary = true, updated_at = now() where user_id = $1 and device_id = $2 and status = 'active' and deleted = false`, user.UserID, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if err := tx.Commit(ctx); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{"device_id": deviceID, "is_primary": true}, nil)
}

func (h *Handler) snapshot(c *gin.Context) {
	deviceID := c.Param("device_id")
	user := auth.Current(c)
	if err := h.ensureBound(c.Request.Context(), user.UserID, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	data, err := h.status(c.Request.Context(), StatusRequest{DeviceID: deviceID})
	httpx.AppJSON(c, data, err)
}

func (h *Handler) ensureBound(ctx context.Context, userID, deviceID string) error {
	var one int
	err := h.pool.QueryRow(ctx, `
		select 1 from backend.user_device_bindings
		where user_id = $1 and device_id = $2 and status = 'active' and deleted = false`, userID, deviceID).Scan(&one)
	if err == pgx.ErrNoRows {
		return httpx.NotFound("DEVICE_NOT_BOUND")
	}
	return err
}

func isoPtr(t *time.Time) any {
	if t == nil {
		return nil
	}
	return t.UTC().Format(time.RFC3339Nano)
}
