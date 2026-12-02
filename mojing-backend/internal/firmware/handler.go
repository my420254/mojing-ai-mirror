// Package firmware 负责魔镜设备的固件版本检查、OTA 升级指令编排、固件包火山引擎 TOS 存储及厂商发布能力。
//
// 在三端架构（小程序端 <-> mojing-backend <-> mojing_agent / 魔镜硬件端）中的定位：
//   - 小程序端（App 路由）：查询设备最新可用固件（GET /devices/:device_id/firmware/latest）、触发 OTA（POST /devices/:device_id/firmware/ota）；
//   - 厂商/产线管理端（internal/vendor）：调用 PublishArtifact 上传固件包至 TOS 并写入版本表，调用 StartOTARelease 指定版本推送 OTA；
//   - 魔镜硬件端：通过 MQTT 收到 `firmware_update` 指令后，访问公开短链 `/api/mojing/firmware/releases/:release_id/download` 302 跳转至 TOS 拉取固件包。
package firmware

import (
	"context"
	"fmt"
	"net/url"
	"strings"
	"sync"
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

// Handler 聚合固件域所需的数据库连接池、设备指令协调器以及火山引擎 TOS 客户端懒加载状态。
type Handler struct {
	// pool 为 PostgreSQL 连接池，操作 devices / firmware_releases / device_commands / media_assets 表。
	pool *pgxpool.Pool
	// devices 为设备领域处理器，复用绑定校验（EnsureBound）与指令创建下发（CreateCommand）。
	devices *device.Handler
	// cfg 保存全局运行配置快照（包含 VolcTOS 存储凭据与 StableMediaBaseURL 外网基址）。
	cfg config.Config
	// tosOnce 保证并发请求下 TOS SDK 客户端仅初始化一次，避免重复创建连接池或竞态写字段。
	tosOnce sync.Once
	// tosCached 缓存懒加载成功的 TOS 存储封装实例。
	tosCached *firmwareStore
	// tosErr 记录首次初始化 TOS 客户端失败时的错误，后续调用快速失败。
	tosErr error
}

// New 创建固件域 Handler 实例（TOS 客户端采用首次使用时懒加载，避免未配置 TOS 时阻断服务启动）。
func New(pool *pgxpool.Pool, devices *device.Handler, cfg config.Config) *Handler {
	return &Handler{pool: pool, devices: devices, cfg: cfg}
}

// Register 将需要用户登录态的小程序端固件检查与 OTA 触发接口挂载到认证路由组。
func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/devices/:device_id/firmware/latest", h.latest)
	g.POST("/devices/:device_id/firmware/ota", h.startOTA)
}

// otaBody 描述小程序端发起 OTA 升级时的可选请求体。
type otaBody struct {
	// Source 标识触发来源，当前小程序端仅允许为空或 "app"。
	Source string `json:"source"`
}

// latest 处理小程序端查询设备当前固件版本与最新可升级版本的请求。
func (h *Handler) latest(c *gin.Context) {
	deviceID := c.Param("device_id")
	user := auth.Current(c)
	ctx := c.Request.Context()
	// 越权防护：确认当前登录用户与目标设备存在有效绑定关系（IDOR 防护）。
	if err := h.devices.EnsureBound(ctx, user.UserID, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	data, err := h.latestForDevice(ctx, deviceID)
	httpx.AppJSON(c, data, err)
}

// startOTA 处理小程序端用户点击"立即升级"发起的 OTA 请求。
func (h *Handler) startOTA(c *gin.Context) {
	deviceID := c.Param("device_id")
	user := auth.Current(c)
	ctx := c.Request.Context()
	// 越权防护：仅允许设备绑定人触发该设备的 OTA 升级。
	if err := h.devices.EnsureBound(ctx, user.UserID, deviceID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	var body otaBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	// 白名单校验指令来源字段，防止小程序侧伪造 "vendor" 等特权来源。
	if src := strings.TrimSpace(body.Source); src != "" && src != "app" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("FIRMWARE_COMMAND_SOURCE_INVALID"))
		return
	}
	// 实时查询设备当前版本与云端最新已发布版本，避免使用前端传参导致版本降级或伪造 URL。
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
	// 创建并下发 firmware_update MQTT 指令，同时更新设备表 OTA 目标状态。
	data, err := h.startOTAForRelease(ctx, deviceID, user.UserID, release, c.GetHeader("X-Trace-Id"), "app")
	httpx.AppJSON(c, data, err)
}

// latestForDevice 查询设备型号与通道，匹配云端最新固件版本并判断是否可升级。
func (h *Handler) latestForDevice(ctx context.Context, deviceID string) (gin.H, error) {
	var hardwareModel, channel, currentVersion string
	var currentCode int
	// 读取设备硬件型号、固件通道（如 stable/beta）及当前版本号；NULL 版本号兜底为空串/0。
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
	// 按 hardware_model + firmware_channel 查询标记为 is_latest=true 的最新已发布固件。
	release, err := h.queryLatestRelease(ctx, hardwareModel, channel)
	if err == pgx.ErrNoRows {
		// 该型号/通道尚未发布任何最新固件时，优雅降级返回 upgrade_available=false 而非报错。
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
	// 版本升级判定策略：优先比较整型 version_code（严格大于才允许升级，防止降级）；
	// 若设备尚未上报整型 current_firmware_version_code（为 0），则退化为版本名字符串不等对比。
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

// queryLatestRelease 查询指定硬件型号与固件通道下最新且已发布的固件记录。
func (h *Handler) queryLatestRelease(ctx context.Context, hardwareModel, channel string) (gin.H, error) {
	var (
		releaseID, hw, ch, versionName, artifactKey, artifactAssetID string
		versionCode                                                  int
		fileSize                                                     *int64
		checksumMD5, checksumSHA256, releaseNotes                    string
	)
	// 按 version_code 降序、released_at 降序取 Top 1，确保即使历史上存在多条 is_latest=true 脏数据也能取到最高版本。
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

// startOTAForRelease 检查是否存在进行中的 OTA 任务，然后创建并发布 MQTT 升级指令且更新设备状态。
func (h *Handler) startOTAForRelease(ctx context.Context, deviceID, userID string, release gin.H, traceID, source string) (gin.H, error) {
	var inFlight bool
	// 并发/重复下发防护：若该设备已有处于进行态（created/accepted/published/sent/executing）的 firmware_update 指令，
	// 拒绝新请求并返回 FIRMWARE_OTA_ALREADY_IN_PROGRESS，避免设备同时执行两个固件包刷写导致变砖。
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
	// 构造下发给魔镜端 OTA Daemon 的指令载荷，包含稳定下载链接、MD5 校验值与文件字节大小。
	params := map[string]any{
		"firmware_release_id": releaseID,
		"version_code":        versionCode,
		"version_name":        versionName,
		"download_url":        downloadURL,
		"file_md5":            fileMD5,
		"file_size":           fileSize,
	}
	// 生成全局唯一的指令 ID：`cmd_<deviceID哈希前12位>_<毫秒时间戳>_<UUIDv7尾部8位CSPRNG熵>`，便于端云幂等追踪。
	commandID := fmt.Sprintf("cmd_%s_%d_%s", auth.HashSecret(deviceID)[:12], time.Now().UnixMilli(), strings.ReplaceAll(uuid.Must(uuid.NewV7()).String(), "-", "")[24:])
	if source == "" {
		source = "app"
	}
	// 调用设备处理器入库指令并通过 MQTT 下发（最后一个参数 true 表示立即推送到 Broker）。
	rec, err := h.devices.CreateCommand(ctx, commandID, deviceID, userID, source, "firmware_update", params, traceID, true)
	if err != nil {
		return nil, err
	}
	// 同步刷新设备表上的目标固件版本、OTA 状态为 sent，并清空上一次 OTA 遗留的错误信息。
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
	// 在标准指令返回体基础上补充本次固件升级版本元数据，方便小程序与厂商端展示。
	resp := device.AppCommandResponse(rec)
	resp["firmware_release_id"] = releaseID
	resp["device_id"] = deviceID
	resp["version_name"] = versionName
	resp["version_code"] = versionCode
	return resp, nil
}

// releaseMap 将数据库扫描出的固件版本字段组装为统一的 API 响应字典，并注入稳定下载链接。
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

// stableFirmwareDownloadURL 根据运行时配置的 StableMediaBaseURL 构造固件稳定下载入口 URL。
// 若配置了合法的公网协议与域名，则拼接绝对 URL；否则返回相对路径。
func stableFirmwareDownloadURL(cfg config.Config, releaseID string) string {
	base := strings.TrimSpace(cfg.Runtime.StableMediaBaseURL)
	if parsed, err := url.Parse(base); err == nil && parsed.Scheme != "" && parsed.Host != "" {
		return parsed.Scheme + "://" + parsed.Host + "/api/mojing/firmware/releases/" + releaseID + "/download"
	}
	return "/api/mojing/firmware/releases/" + releaseID + "/download"
}
