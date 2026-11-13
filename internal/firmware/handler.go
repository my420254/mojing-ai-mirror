package firmware

import (
	"context"
	"fmt"
	"net/url"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/device"
	"mojing-backend/internal/httpx"
)

type Handler struct {
	pool    *pgxpool.Pool
	devices *device.Handler
	cfg     config.Config
}

func New(pool *pgxpool.Pool, devices *device.Handler, cfg config.Config) *Handler {
	return &Handler{pool: pool, devices: devices, cfg: cfg}
}

func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/devices/:device_id/firmware/latest", h.latest)
	g.POST("/devices/:device_id/firmware/ota", h.startOTA)
}

type otaBody struct {
	Source string `json:"source"`
}

func (h *Handler) latest(c *gin.Context) {
	deviceID := c.Param("device_id")
	user := auth.Current(c)
	ctx := c.Request.Context()
	if err := h.devices.EnsureBound(ctx, user.UserID, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	data, err := h.latestForDevice(ctx, deviceID)
	httpx.AppJSON(c, data, err)
}

func (h *Handler) startOTA(c *gin.Context) {
	deviceID := c.Param("device_id")
	user := auth.Current(c)
	ctx := c.Request.Context()
	if err := h.devices.EnsureBound(ctx, user.UserID, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	var body otaBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	if src := strings.TrimSpace(body.Source); src != "" && src != "app" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("FIRMWARE_COMMAND_SOURCE_INVALID"))
		return
	}
	latest, err := h.latestForDevice(ctx, deviceID)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	upgrade, _ := latest["upgrade_available"].(bool)
	if !upgrade {
		httpx.AppJSON(c, nil, httpx.Business("FIRMWARE_NOT_UPGRADABLE"))
		return
	}
	release, _ := latest["release"].(gin.H)
	if release == nil {
		httpx.AppJSON(c, nil, httpx.Business("FIRMWARE_NOT_UPGRADABLE"))
		return
	}
	data, err := h.startOTAForRelease(ctx, deviceID, user.UserID, release, c.GetHeader("X-Trace-Id"), "app")
	httpx.AppJSON(c, data, err)
}

func (h *Handler) latestForDevice(ctx context.Context, deviceID string) (gin.H, error) {
	var hardwareModel, channel, currentVersion string
	var currentCode int
	err := h.pool.QueryRow(ctx, `
		select hardware_model, firmware_channel, coalesce(current_firmware_version,''),
		       coalesce(current_firmware_version_code, 0)
		from backend.devices
		where id = $1 and deleted = false
	`, deviceID).Scan(&hardwareModel, &channel, &currentVersion, &currentCode)
	if err == pgx.ErrNoRows {
		return nil, httpx.NotFound("DEVICE_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	release, err := h.queryLatestRelease(ctx, hardwareModel, channel)
	if err == pgx.ErrNoRows {
		return gin.H{
			"device_id":            deviceID,
			"hardware_model":       hardwareModel,
			"firmware_channel":     channel,
			"current_version":      currentVersion,
			"current_version_code": currentCode,
			"upgrade_available":    false,
			"release":              nil,
		}, nil
	}
	if err != nil {
		return nil, err
	}
	latestCode, _ := release["version_code"].(int)
	latestName, _ := release["version_name"].(string)
	upgrade := latestCode > currentCode
	if currentCode == 0 {
		upgrade = latestName != currentVersion
	}
	return gin.H{
		"device_id":            deviceID,
		"hardware_model":       hardwareModel,
		"firmware_channel":     channel,
		"current_version":      currentVersion,
		"current_version_code": currentCode,
		"upgrade_available":    upgrade,
		"release":              release,
	}, nil
}

func (h *Handler) queryLatestRelease(ctx context.Context, hardwareModel, channel string) (gin.H, error) {
	var (
		releaseID, hw, ch, versionName, artifactKey, artifactAssetID string
		versionCode                                                  int
		fileSize                                                     *int64
		checksumMD5, checksumSHA256, releaseNotes                    string
	)
	err := h.pool.QueryRow(ctx, `
		select fr.id::text, fr.hardware_model, fr.firmware_channel, fr.version_code, fr.version_name,
		       fr.artifact_object_key, coalesce(fr.artifact_media_asset_id::text,''),
		       fr.file_size_bytes, coalesce(fr.checksum_md5,''), coalesce(fr.checksum_sha256,''),
		       coalesce(fr.release_notes, fr.description, '')
		from backend.firmware_releases fr
		left join backend.media_assets ma on ma.id = fr.artifact_media_asset_id and ma.deleted = false
		where fr.hardware_model = $1 and fr.firmware_channel = $2
		  and fr.release_status = 'released' and fr.is_latest = true and fr.deleted = false
		order by fr.version_code desc, fr.released_at desc
		limit 1
	`, hardwareModel, channel).Scan(
		&releaseID, &hw, &ch, &versionCode, &versionName, &artifactKey, &artifactAssetID,
		&fileSize, &checksumMD5, &checksumSHA256, &releaseNotes,
	)
	if err != nil {
		return nil, err
	}
	return releaseMap(h.cfg, releaseID, hw, ch, versionCode, versionName, artifactKey, artifactAssetID, fileSize, checksumMD5, checksumSHA256, releaseNotes), nil
}

func (h *Handler) startOTAForRelease(ctx context.Context, deviceID, userID string, release gin.H, traceID, source string) (gin.H, error) {
	var inFlight bool
	err := h.pool.QueryRow(ctx, `
		select exists(
			select 1 from backend.device_commands
			where device_id=$1 and command_name='firmware_update' and deleted=false
			  and status in ('created','accepted','published','sent','executing')
		)
	`, deviceID).Scan(&inFlight)
	if err != nil {
		return nil, err
	}
	if inFlight {
		return nil, httpx.Business("FIRMWARE_OTA_ALREADY_IN_PROGRESS")
	}
	releaseID, _ := release["release_id"].(string)
	versionName, _ := release["version_name"].(string)
	versionCode, _ := release["version_code"].(int)
	downloadURL, _ := release["download_url"].(string)
	fileMD5, _ := release["file_md5"].(string)
	var fileSize int64
	if v, ok := release["file_size"].(int64); ok {
		fileSize = v
	}
	params := map[string]any{
		"firmware_release_id": releaseID,
		"version_code":        versionCode,
		"version_name":        versionName,
		"download_url":        downloadURL,
		"file_md5":            fileMD5,
		"file_size":           fileSize,
	}
	commandID := fmt.Sprintf("cmd_%s_%d_%s", auth.HashSecret(deviceID)[:12], time.Now().UnixMilli(), strings.ReplaceAll(uuid.NewString(), "-", "")[:8])
	if source == "" {
		source = "app"
	}
	rec, err := h.devices.CreateCommand(ctx, commandID, deviceID, userID, source, "firmware_update", params, traceID, true)
	if err != nil {
		return nil, err
	}
	_, err = h.pool.Exec(ctx, `
		update backend.devices
		set target_firmware_release_id = $2,
		    target_firmware_version = $3,
		    target_firmware_version_code = $4,
		    ota_status = 'sent',
		    last_ota_command_id = $5,
		    last_ota_error_code = null,
		    last_ota_error_message = null,
		    updated_at = now()
		where id = $1 and deleted = false
	`, deviceID, releaseID, versionName, versionCode, rec.CommandID)
	if err != nil {
		return nil, err
	}
	resp := device.AppCommandResponse(rec)
	resp["firmware_release_id"] = releaseID
	resp["device_id"] = deviceID
	resp["version_name"] = versionName
	resp["version_code"] = versionCode
	return resp, nil
}

func releaseMap(cfg config.Config, releaseID, hw, ch string, versionCode int, versionName, artifactKey, artifactAssetID string, fileSize *int64, checksumMD5, checksumSHA256, releaseNotes string) gin.H {
	var size int64
	if fileSize != nil {
		size = *fileSize
	}
	return gin.H{
		"release_id":              releaseID,
		"hardware_model":          hw,
		"firmware_channel":        ch,
		"version_code":            versionCode,
		"version_name":            versionName,
		"artifact_object_key":     artifactKey,
		"artifact_media_asset_id": artifactAssetID,
		"download_url":            stableFirmwareDownloadURL(cfg, releaseID),
		"file_md5":                checksumMD5,
		"checksum_sha256":         checksumSHA256,
		"file_size":               size,
		"release_notes":           releaseNotes,
	}
}

func stableFirmwareDownloadURL(cfg config.Config, releaseID string) string {
	base := strings.TrimSpace(cfg.Runtime.StableMediaBaseURL)
	if parsed, err := url.Parse(base); err == nil && parsed.Scheme != "" && parsed.Host != "" {
		return parsed.Scheme + "://" + parsed.Host + "/api/mojing/firmware/releases/" + releaseID + "/download"
	}
	return "/api/mojing/firmware/releases/" + releaseID + "/download"
}
