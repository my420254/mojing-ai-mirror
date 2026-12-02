package device

import (
	"context"
	"errors"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
)

type createPairingSessionReq struct {
	DeviceHint    string `json:"device_hint"`
	OperationType string `json:"operation_type"`
	DeviceID      string `json:"device_id"`
}

type pairingSessionRow struct {
	ID            string
	UserID        string
	DeviceID      *string
	OperationType string
	Status        string
	ExpiresAt     time.Time
	StartedAt     *time.Time
	WiFiSentAt    *time.Time
	DeviceRegAt   *time.Time
	MQTTOnlineAt  *time.Time
	ActivatedAt   *time.Time
	BoundAt       *time.Time
	CompletedAt   *time.Time
	CancelledAt   *time.Time
	FailedAt      *time.Time
	LastErrCode   *string
	LastErrMsg    *string
}

func (h *Handler) createPairingSession(c *gin.Context) {
	user := auth.Current(c)
	var body createPairingSessionReq
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	operation := body.OperationType
	if operation == "" {
		operation = "initial"
	}
	deviceID := strings.TrimSpace(body.DeviceID)
	if !inSet(operation, "initial", "reconfigure") || (operation == "initial" && deviceID != "") {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("PAIRING_OPERATION_INVALID"))
		return
	}
	deviceSN := ""
	ctx := c.Request.Context()
	if operation == "initial" {
		if err := h.ensureUserHasPhone(ctx, user.UserID); err != nil {
			httpx.AppJSON(c, nil, err)
			return
		}
	}
	if operation == "reconfigure" {
		if deviceID == "" {
			httpx.AppJSON(c, nil, httpx.InvalidParameter("DEVICE_ID_REQUIRED"))
			return
		}
		if err := h.ensureBound(ctx, user.UserID, deviceID); err != nil {
			httpx.AppJSON(c, nil, err)
			return
		}
		if err := h.pool.QueryRow(ctx, `select coalesce(device_sn,'') from backend.devices where id=$1 and deleted=false`, deviceID).Scan(&deviceSN); err != nil {
			httpx.AppJSON(c, nil, err)
			return
		}
	}
	token := "pair_" + randomToken()
	sessionID := uuid.Must(uuid.NewV7()).String()
	traceID := c.GetHeader("X-Trace-Id")
	ttl := pairingSessionTTLSeconds()
	var id, uid, status string
	var expiresAt time.Time
	err := h.pool.QueryRow(ctx, `
		insert into backend.device_pairing_sessions
		  (id, user_id, device_hint, pairing_token_hash, status, expires_at, trace_id, operation_type, device_id)
		values ($1,$2,$3,$4,'pending',now() + ($6 * interval '1 second'),$5,$7,nullif($8,'')::uuid)
		returning id::text, user_id::text, status, expires_at
	`, sessionID, user.UserID, nullText(body.DeviceHint), auth.HashSecret(token), nullText(traceID), ttl, operation, deviceID).Scan(&id, &uid, &status, &expiresAt)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{
		"pairing_session_id": id,
		"pairing_token":      token,
		"operation_type":     operation,
		"device_id":          deviceID,
		"device_sn":          deviceSN,
		"user_id":            uid,
		"status":             status,
		"expires_at":         expiresAt.UTC().Format(time.RFC3339Nano),
	}, nil)
}

func (h *Handler) pairingSessionStatus(c *gin.Context) {
	user := auth.Current(c)
	sessionID := c.Param("pairing_session_id")
	ctx := c.Request.Context()
	if err := h.expirePairingSessionIfNeeded(ctx, sessionID, user.UserID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	row, err := h.loadPairingSession(ctx, sessionID, user.UserID)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if row.OperationType == "reconfigure" && row.DeviceID != nil {
		if err := h.ensureBound(ctx, user.UserID, *row.DeviceID); err != nil {
			httpx.AppJSON(c, nil, err)
			return
		}
	}
	httpx.AppJSON(c, pairingStatusMap(row), nil)
}

func (h *Handler) confirmPairingWiFiSent(c *gin.Context) {
	user := auth.Current(c)
	sessionID := c.Param("pairing_session_id")
	ctx := c.Request.Context()
	row, err := h.updatePairingSessionReturning(ctx, `
		update backend.device_pairing_sessions
		set wifi_sent_at = coalesce(wifi_sent_at, now()),
		    status = case when status = 'pending' then 'wifi_sent' else status end,
		    updated_at = now()
		where id = $1 and user_id = $2 and expires_at > now()
		  and status not in ('timeout','cancelled','failed')
		  and deleted = false
		returning `+pairingSessionSelectCols, sessionID, user.UserID)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if row.OperationType == "reconfigure" && row.DeviceID != nil {
		if err := h.ensureBound(ctx, user.UserID, *row.DeviceID); err != nil {
			httpx.AppJSON(c, nil, err)
			return
		}
	}
	httpx.AppJSON(c, pairingStatusMap(row), nil)
}

func (h *Handler) cancelPairingSession(c *gin.Context) {
	user := auth.Current(c)
	sessionID := c.Param("pairing_session_id")
	ctx := c.Request.Context()
	row, err := h.updatePairingSessionReturning(ctx, `
		update backend.device_pairing_sessions
		set status = 'cancelled',
		    cancelled_at = coalesce(cancelled_at, now()),
		    updated_at = now()
		where id = $1 and user_id = $2
		  and status not in ('success','timeout','cancelled','failed')
		  and deleted = false
		returning `+pairingSessionSelectCols, sessionID, user.UserID)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if row.OperationType == "reconfigure" && row.DeviceID != nil {
		if err := h.ensureBound(ctx, user.UserID, *row.DeviceID); err != nil {
			httpx.AppJSON(c, nil, err)
			return
		}
	}
	httpx.AppJSON(c, pairingStatusMap(row), nil)
}

const pairingSessionSelectCols = `
	id::text, user_id::text, device_id::text, operation_type, status, expires_at,
	started_at, wifi_sent_at, device_registered_at, mqtt_online_at, activated_at, bound_at,
	completed_at, cancelled_at, failed_at, last_error_code, last_error_message`

func (h *Handler) expirePairingSessionIfNeeded(ctx context.Context, sessionID, userID string) error {
	_, err := h.pool.Exec(ctx, `
		update backend.device_pairing_sessions
		set status = 'timeout', updated_at = now()
		where id = $1 and user_id = $2 and expires_at <= now()
		  and status not in ('success','timeout','cancelled','failed')
		  and deleted = false
	`, sessionID, userID)
	return err
}

func (h *Handler) loadPairingSession(ctx context.Context, sessionID, userID string) (*pairingSessionRow, error) {
	row := &pairingSessionRow{}
	err := h.pool.QueryRow(ctx, `select `+pairingSessionSelectCols+`
		from backend.device_pairing_sessions
		where id = $1 and user_id = $2 and deleted = false`, sessionID, userID).Scan(
		&row.ID, &row.UserID, &row.DeviceID, &row.OperationType, &row.Status, &row.ExpiresAt,
		&row.StartedAt, &row.WiFiSentAt, &row.DeviceRegAt, &row.MQTTOnlineAt, &row.ActivatedAt, &row.BoundAt,
		&row.CompletedAt, &row.CancelledAt, &row.FailedAt, &row.LastErrCode, &row.LastErrMsg,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("PAIRING_SESSION_NOT_FOUND")
	}
	if err != nil {
		var pgErr *pgconn.PgError
		if errors.As(err, &pgErr) && pgErr.Code == "22P02" {
			return nil, httpx.NotFound("PAIRING_SESSION_NOT_FOUND")
		}
		return nil, err
	}
	return row, nil
}

func (h *Handler) updatePairingSessionReturning(ctx context.Context, query string, args ...any) (*pairingSessionRow, error) {
	row := &pairingSessionRow{}
	err := h.pool.QueryRow(ctx, query, args...).Scan(
		&row.ID, &row.UserID, &row.DeviceID, &row.OperationType, &row.Status, &row.ExpiresAt,
		&row.StartedAt, &row.WiFiSentAt, &row.DeviceRegAt, &row.MQTTOnlineAt, &row.ActivatedAt, &row.BoundAt,
		&row.CompletedAt, &row.CancelledAt, &row.FailedAt, &row.LastErrCode, &row.LastErrMsg,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound("PAIRING_SESSION_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	return row, nil
}

func (h *Handler) markPairingBound(ctx context.Context, deviceID, userID string) error {
	if _, err := h.pool.Exec(ctx, `
		update backend.device_pairing_sessions
		set bound_at = coalesce(bound_at, now()), updated_at = now()
		where device_id = $1
		  and user_id = $2
		  and expires_at > now()
		  and status not in ('success','timeout','cancelled','failed')
		  and deleted = false
	`, deviceID, userID); err != nil {
		return err
	}
	return h.refreshPairingProgress(ctx, deviceID)
}

func (h *Handler) refreshPairingProgress(ctx context.Context, deviceID string) error {
	_, err := h.pool.Exec(ctx, `
		update backend.device_pairing_sessions
		set completed_at = case
		      when (operation_type = 'reconfigure' and wifi_sent_at is not null and mqtt_online_at >= wifi_sent_at) or (operation_type = 'initial' and device_registered_at is not null and mqtt_online_at is not null and activated_at is not null and bound_at is not null)
		      then coalesce(completed_at, now())
		      else completed_at
		    end,
		    status = case
		      when (operation_type = 'reconfigure' and wifi_sent_at is not null and mqtt_online_at >= wifi_sent_at) or (operation_type = 'initial' and device_registered_at is not null and mqtt_online_at is not null and activated_at is not null and bound_at is not null) then 'success'
		      when operation_type = 'reconfigure' then case when wifi_sent_at is not null then 'wifi_sent' else 'pending' end
		      when bound_at is not null then 'bound'
		      when activated_at is not null then 'activated'
		      when mqtt_online_at is not null then 'mqtt_online'
		      when device_registered_at is not null then 'device_registered'
		      when wifi_sent_at is not null then 'wifi_sent'
		      else status
		    end,
		    updated_at = now()
		where device_id = $1
		  and (operation_type = 'initial' or exists (select 1 from backend.user_device_bindings b where b.device_id = device_pairing_sessions.device_id and b.user_id = device_pairing_sessions.user_id and b.status='active' and b.deleted=false))
		  and expires_at > now()
		  and status not in ('success','timeout','cancelled','failed')
		  and deleted = false
	`, deviceID)
	return err
}

func pairingStatusMap(row *pairingSessionRow) gin.H {
	deviceID := ""
	if row.DeviceID != nil {
		deviceID = *row.DeviceID
	}
	return gin.H{
		"pairing_session_id":   row.ID,
		"operation_type":       row.OperationType,
		"user_id":              row.UserID,
		"device_id":            deviceID,
		"status":               row.Status,
		"expires_at":           isoTimeVal(row.ExpiresAt),
		"started_at":           isoPtr(row.StartedAt),
		"wifi_sent_at":         isoPtr(row.WiFiSentAt),
		"device_registered_at": isoPtr(row.DeviceRegAt),
		"mqtt_online_at":       isoPtr(row.MQTTOnlineAt),
		"activated_at":         isoPtr(row.ActivatedAt),
		"bound_at":             isoPtr(row.BoundAt),
		"completed_at":         isoPtr(row.CompletedAt),
		"cancelled_at":         isoPtr(row.CancelledAt),
		"failed_at":            isoPtr(row.FailedAt),
		"last_error_code":      strOrEmpty(row.LastErrCode),
		"last_error_message":   strOrEmpty(row.LastErrMsg),
	}
}

func isoTimeVal(t time.Time) string {
	return t.UTC().Format(time.RFC3339Nano)
}

func strOrEmpty(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}
