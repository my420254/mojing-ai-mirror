// Package license 负责魔镜设备的第三方能力授权（如火山引擎 RTC License）状态查询、设备端激活与凭据下发。
//
// 在三端架构中的定位：
//   - 小程序端（App 路由）：通过 `GET /devices/:device_id/license` 查询设备的火山 RTC 授权激活状态与重试错误信息；
//   - 魔镜硬件端（`/internal/devices/:device_id/license/activate`、`/internal/devices/:device_id/license-credential`）：
//     由 `internal/device/register_internal.go` 鉴权后回调本包的 `ActivateLicense` 与 `LicenseCredential`。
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

// Handler 封装 License 领域所需的数据库连接池与设备归属校验能力。
type Handler struct {
	// pool 为 PostgreSQL 连接池，读写 `backend.device_licenses` 与 `backend.devices`。
	pool *pgxpool.Pool
	// devices 为设备处理器，用于校验小程序用户与设备的绑定关系（EnsureBound）。
	devices *device.Handler
}

// New 创建 License 领域 Handler 实例。
func New(pool *pgxpool.Pool, devices *device.Handler) *Handler {
	return &Handler{pool: pool, devices: devices}
}

// Register 将需要用户登录态的小程序端 License 状态查询接口挂载到受保护路由组。
func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/devices/:device_id/license", h.status)
}

// statusQuery 定义查询 License 状态时支持的 URL Query 参数。
type statusQuery struct {
	// Provider 指定授权提供商标识，默认为 "volc_rtc"。
	Provider string `form:"provider"`
}

// status 处理小程序端查询设备 License 状态的 HTTP 请求。
func (h *Handler) status(c *gin.Context) {
	deviceID := c.Param("device_id")
	user := auth.Current(c)
	ctx := c.Request.Context()
	// 越权防护：验证当前用户拥有该设备的有效绑定关系。
	if err := h.devices.EnsureBound(ctx, user.UserID, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	var q statusQuery
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	// 未传入 provider 查询参数时默认查询火山 RTC 授权记录。
	provider := strings.TrimSpace(q.Provider)
	if provider == "" {
		provider = "volc_rtc"
	}
	data, err := h.licenseStatus(ctx, deviceID, provider)
	httpx.AppJSON(c, data, err)
}

// licenseStatus 从 `backend.device_licenses` 查询指定设备与 provider 的完整 License 详情。
// 找不到有效记录时返回 `DEVICE_LICENSE_NOT_FOUND`（404 业务错误）。
func (h *Handler) licenseStatus(ctx context.Context, deviceID, provider string) (gin.H, error) {
	var (
		licenseID, devID, licProvider, productNo, providerHash, licenseType, providerDeviceType string
		licenseStatus, credentialKey, credentialAssetID, providerPayloadText                    string
		lastErrorCode, lastErrorMessage, traceID                                                string
		retryCount                                                                              int
		boundAt, activatedAt, lastRetryAt, updatedAt                                            *time.Time
	)
	// 所有可空文本列均使用 coalesce 转为空串以简化 Scan，时间戳列使用 *time.Time 保留 NULL 语义。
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
	// 将数据库存储的 JSONB 文本解析为结构化 map；空值或历史非标准文本兜底为空 map。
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

// isoTime 将可空 *time.Time 格式化为 UTC RFC3339Nano 字符串；为 nil 或零值时返回 JSON null。
func isoTime(t *time.Time) any {
	if t == nil || t.IsZero() {
		return nil
	}
	return t.UTC().Format(time.RFC3339Nano)
}
