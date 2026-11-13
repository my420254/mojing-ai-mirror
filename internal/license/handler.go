package license

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/device"
	"mojing-backend/internal/httpx"
)

type Handler struct {
	pool    *pgxpool.Pool
	devices *device.Handler
}

func New(pool *pgxpool.Pool, devices *device.Handler) *Handler {
	return &Handler{pool: pool, devices: devices}
}

func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/devices/:device_id/license", h.status)
}

type statusQuery struct {
	Provider string `form:"provider"`
}

func (h *Handler) status(c *gin.Context) {
	deviceID := c.Param("device_id")
	user := auth.Current(c)
	ctx := c.Request.Context()
	if err := h.devices.EnsureBound(ctx, user.UserID, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	var q statusQuery
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	provider := strings.TrimSpace(q.Provider)
	if provider == "" {
		provider = "volc_rtc"
	}
	data, err := h.licenseStatus(ctx, deviceID, provider)
	httpx.AppJSON(c, data, err)
}

func (h *Handler) licenseStatus(ctx context.Context, deviceID, provider string) (gin.H, error) {
	var (
		licenseID, devID, licProvider, productNo, providerHash, licenseType, providerDeviceType string
		licenseStatus, credentialKey, credentialAssetID, providerPayloadText                    string
		lastErrorCode, lastErrorMessage, traceID                                                string
		retryCount                                                                              int
		boundAt, activatedAt, lastRetryAt, updatedAt                                            *time.Time
	)
	err := h.pool.QueryRow(ctx, `
		select id::text, device_id::text, license_provider, coalesce(product_no,''),
		       coalesce(provider_device_id_hash,''), coalesce(license_type,''),
		       coalesce(provider_device_type,''), license_status,
		       coalesce(credential_object_key,''), coalesce(credential_media_asset_id::text,''),
		       provider_payload::text,
		       coalesce(last_error_code,''), coalesce(last_error_message,''),
		       retry_count, coalesce(trace_id,''),
		       bound_at, activated_at, last_retry_at, updated_at
		from backend.device_licenses
		where device_id = $1 and license_provider = $2 and deleted = false
	`, deviceID, provider).Scan(
		&licenseID, &devID, &licProvider, &productNo, &providerHash, &licenseType, &providerDeviceType,
		&licenseStatus, &credentialKey, &credentialAssetID, &providerPayloadText,
		&lastErrorCode, &lastErrorMessage, &retryCount, &traceID,
		&boundAt, &activatedAt, &lastRetryAt, &updatedAt,
	)
	if err == pgx.ErrNoRows {
		return nil, httpx.NotFound("DEVICE_LICENSE_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	providerPayload := map[string]any{}
	if strings.TrimSpace(providerPayloadText) != "" {
		_ = json.Unmarshal([]byte(providerPayloadText), &providerPayload)
	}
	return gin.H{
		"license_id":                licenseID,
		"device_id":                 devID,
		"license_provider":          licProvider,
		"product_no":                productNo,
		"provider_device_id_hash":   providerHash,
		"license_type":              licenseType,
		"provider_device_type":      providerDeviceType,
		"license_status":            licenseStatus,
		"credential_object_key":     credentialKey,
		"credential_media_asset_id": credentialAssetID,
		"provider_payload":          providerPayload,
		"last_error_code":           lastErrorCode,
		"last_error_message":        lastErrorMessage,
		"retry_count":               retryCount,
		"trace_id":                  traceID,
		"bound_at":                  isoTime(boundAt),
		"activated_at":              isoTime(activatedAt),
		"last_retry_at":             isoTime(lastRetryAt),
		"updated_at":                isoTime(updatedAt),
	}, nil
}

func isoTime(t *time.Time) any {
	if t == nil || t.IsZero() {
		return nil
	}
	return t.UTC().Format(time.RFC3339Nano)
}
