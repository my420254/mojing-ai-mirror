// Package vendor 提供 `/vendor/mojing/*` 厂商产线测试与固件运维接口，服务于硬件工厂烧录、产测与定点 OTA 验证。
//
// 在三端架构（小程序端 <-> mojing-backend <-> 产线/硬件端）中的定位：
//   - 鉴权方式：独立于小程序 JWT，通过 `Authorization: Bearer <vendor_token>` 检索 `backend.vendor_test_tokens`
//     （仅校验 `auth.HashSecret(bearer)`，不在数据库存明文 Token）；
//   - 核心能力：固件列表查询、64MiB 上限固件上传发布（委托 `internal/firmware.PublishArtifact`）、
//     产线注册密钥引导信息下发（带 `Cache-Control: no-store` 防缓存及强制审计）、单台设备 OTA 状态查询与定点 OTA 推送；
//   - 审计合规：所有写操作与敏感密钥读取均写入 `backend.admin_operation_audits` 表留痕。
package vendor

import (
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"strconv"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"github.com/jackc/pgx/v5/pgxpool"
	"mojing-backend/internal/dbutil"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/device"
	"mojing-backend/internal/firmware"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

// maxFirmwareUploadBytes 限制厂商上传固件包的最大 HTTP 读取体积为 64 MiB，
// 配合 `io.LimitReader(..., maxFirmwareUploadBytes+1)` 实现精确超限检测而不造成 OOM。
const maxFirmwareUploadBytes = 64 << 20

// Handler 聚合厂商接口所需的数据库连接池、固件服务处理器及系统运行配置。
type Handler struct {
	// db 为 PostgreSQL 连接池，用于查询固件/设备状态、校验厂商 Token 及写入运维审计日志。
	db *pgxpool.Pool
	// fw 为固件领域处理器，复用固件上传 TOS 落库（PublishArtifact）与定点 OTA 推送（StartOTARelease）。
	fw *firmware.Handler
	// cfg 为全局运行配置（读取 DeviceRegistration 产线注册开关、批次与引导密钥）。
	cfg config.Config
}

// New 创建厂商运维 Handler 实例。第三个参数 `_ *device.Handler` 保留以兼容统一装配签名。
func New(db *pgxpool.Pool, fw *firmware.Handler, _ *device.Handler, cfg config.Config) *Handler {
	return &Handler{db: db, fw: fw, cfg: cfg}
}

// Register 将 `/vendor/mojing/*` 路由挂载到 Gin 引擎（内部通过 `h.authorize` 完成厂商 Token 鉴权）。
func (h *Handler) Register(r gin.IRouter) {
	g := r.Group("/vendor/mojing")
	g.GET("/firmware/releases", h.listFirmwareReleases)
	g.POST("/firmware/releases", h.publishFirmwareRelease)
	g.GET("/factory/bootstrap", h.factoryBootstrap)
	g.GET("/devices/:device_id/ota", h.deviceOTAStatus)
	g.POST("/devices/:device_id/firmware/ota", h.startDeviceOTA)
}

// listFirmwareReleases 按可选的 hardware_model 与 firmware_channel 条件查询已发布的固件版本列表（最多 100 条）。
func (h *Handler) listFirmwareReleases(c *gin.Context) {
	if _, err := h.authorize(c); err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	hw := strings.TrimSpace(c.Query("hardware_model"))
	ch := strings.TrimSpace(c.Query("firmware_channel"))
	// 使用 `($1='' or col=$1)` 模式实现可选过滤条件，避免动态拼 SQL 带来注入风险；限制 limit 100 防止大表扫爆响应。
	rows, err := h.db.Query(c.Request.Context(), `
		select id::text, hardware_model, firmware_channel, version_code, version_name,
		       file_size_bytes, coalesce(checksum_md5,''), coalesce(checksum_sha256,''), is_latest,
		       coalesce(release_notes,''), released_at
		from backend.firmware_releases
		where release_status='released' and deleted=false
		  and ($1='' or hardware_model=$1)
		  and ($2='' or firmware_channel=$2)
		order by hardware_model, firmware_channel, version_code desc
		limit 100`, hw, ch)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	// 务必 defer rows.Close()，防止提前 return 或扫描错误时泄漏 pgx 数据库连接。
	defer rows.Close()
	items := make([]gin.H, 0)
	for rows.Next() {
		var (
			releaseID, model, channel, versionName, md5, sha, notes string
			versionCode                                             int
			fileSize                                                *int64
			isLatest                                                bool
			releasedAt                                              any
		)
		if err := rows.Scan(&releaseID, &model, &channel, &versionCode, &versionName, &fileSize, &md5, &sha, &isLatest, &notes, &releasedAt); err != nil {
			httpx.JSON(c, nil, err)
			return
		}
		var size int64
		if fileSize != nil {
			size = *fileSize
		}
		items = append(items, gin.H{
			"firmware_release_id": releaseID, "hardware_model": model, "firmware_channel": channel,
			"version_code": versionCode, "version_name": versionName, "file_size": size,
			"file_md5": md5, "checksum_sha256": sha, "is_latest": isLatest, "release_notes": notes,
			"released_at": releasedAt,
		})
	}
	httpx.JSON(c, gin.H{"items": items}, nil)
}

// publishFirmwareRelease 处理厂商端 multipart/form-data 固件包上传并发布新版本。
func (h *Handler) publishFirmwareRelease(c *gin.Context) {
	token, err := h.authorize(c)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	// 提取 multipart 表单中的 "file" 文件域。
	file, err := c.FormFile("file")
	if err != nil || file == nil {
		httpx.JSON(c, nil, httpx.InvalidParameter("FIRMWARE_FILE_REQUIRED"))
		return
	}
	opened, err := file.Open()
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	defer opened.Close()
	// 经典防 OOM 技巧：LimitReader 多读 1 字节（maxFirmwareUploadBytes+1），
	// 若读到超过 64MiB 说明文件超限，立刻拒绝且不会把几百 MB 恶意文件全读进内存。
	content, err := io.ReadAll(io.LimitReader(opened, maxFirmwareUploadBytes+1))
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	if len(content) == 0 || len(content) > maxFirmwareUploadBytes {
		httpx.JSON(c, nil, httpx.InvalidParameter("FIRMWARE_FILE_SIZE_INVALID"))
		return
	}
	// 厂商通道默认不自动抢占 is_latest（set_latest=false），需经过产线验证后再切换全量最新标记，降低事故半径。
	req := gin.H{
		"filename":         file.Filename,
		"artifact_content": content,
		"hardware_model":   c.PostForm("hardware_model"),
		"firmware_channel": c.PostForm("firmware_channel"),
		"version_name":     c.PostForm("version_name"),
		"version_code":     c.PostForm("version_code"),
		"release_notes":    c.PostForm("release_notes"),
		"set_latest":       false,
	}
	if code := strings.TrimSpace(c.PostForm("version_code")); code != "" {
		if n, convErr := strconv.Atoi(code); convErr == nil {
			req["version_code"] = n
		}
	}
	// 委托固件模块完成 TOS 上传与数据库版本落库。
	release, err := h.fw.PublishArtifact(c.Request.Context(), req)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	releaseID, _ := release["release_id"].(string)
	after, _ := json.Marshal(release)
	// 记录厂商固件发布审计日志（actor_admin_id 标记为 vendor-token:<id> 便于溯源）。
	if _, auditErr := h.db.Exec(c.Request.Context(), `
		insert into backend.admin_operation_audits
		  (id, actor_admin_id, action, target_type, target_id, reason, before_summary, after_summary, trace_id)
		values ($1,$2,'firmware.release.publish.vendor','firmware_release',$3,$4,'{}'::jsonb,$5::jsonb,$6)`,
		uuid.Must(uuid.NewV7()).String(), "vendor-token:"+token.id, releaseID,
		firstText(c.PostForm("reason"), "vendor firmware upload"),
		after, nullText(platform.TraceID(c.Request.Context()))); auditErr != nil {
		slog.WarnContext(c.Request.Context(), "vendor firmware publish audit failed", "release_id", releaseID, "err", auditErr)
	}
	httpx.JSON(c, release, nil)
}

// factoryBootstrap 向产线测试工具下发设备注册引导参数（包含产线注册共享密钥与硬件指纹规范）。
//
// 安全设计：
//  1. 强制设置 `Cache-Control: no-store` 与 `Pragma: no-cache`，禁止代理/CDN/客户端缓存敏感响应；
//  2. 必须先成功写入审计日志（`admin_operation_audits`），审计落库失败则阻断密钥下发（Fail-Closed）；
//  3. 审计日志仅记录 `secret_value_logged: false` 标记，绝不把 `registration_secret` 明文写入数据库日志。
func (h *Handler) factoryBootstrap(c *gin.Context) {
	token, err := h.authorize(c)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	c.Header("Cache-Control", "no-store")
	c.Header("Pragma", "no-cache")
	if !h.cfg.DeviceRegistration.Enabled {
		httpx.JSON(c, nil, httpx.Business("DEVICE_REGISTRATION_DISABLED"))
		return
	}
	secret := strings.TrimSpace(h.cfg.DeviceRegistration.RegistrationSecret)
	if secret == "" {
		httpx.JSON(c, nil, httpx.Business("FACTORY_REGISTRATION_SECRET_UNRESOLVED"))
		return
	}
	// 强审计守卫：在返回产线密钥前必须完成审计落库，若审计表写入失败则拒绝下发密钥。
	_, auditErr := h.db.Exec(c.Request.Context(), `
		insert into backend.admin_operation_audits
		  (id, actor_admin_id, action, target_type, target_id, reason, before_summary, after_summary)
		values ($1,$2,'factory.bootstrap.read','factory','device-registration',
		        'vendor fetched factory test bootstrap','{}'::jsonb,
		        jsonb_build_object('registration_secret_delivered',true,'secret_value_logged',false))`,
		uuid.Must(uuid.NewV7()).String(), "vendor-token:"+token.id)
	if auditErr != nil {
		httpx.JSON(c, nil, httpx.Business("FACTORY_BOOTSTRAP_AUDIT_FAILED"))
		return
	}
	// 返回产线烧录与配网测试所需全量契约参数（AP SSID 模式、设备私钥算法、内部注册端点等）。
	httpx.JSON(c, gin.H{
		"registration_secret":         secret,
		"registration_secret_version": "legacy",
		"factory_batch_id":            h.cfg.DeviceRegistration.FactoryBatchID,
		"factory_manufactured_at":     h.cfg.DeviceRegistration.FactoryManufacturedAtMS,
		"device_type":                 "mojing_mirror",
		"hardware_model":              "mojing_mirror_v1",
		"firmware_channel":            "stable",
		"device_sn":                   "hardware_fingerprint",
		"hardware_fingerprint":        "12 uppercase hexadecimal characters without separators",
		"device_key_algorithm":        "RSA-2048",
		"ap_ssid_pattern":             "MoJing_{device_sn}_AP",
		"ap_ip":                       "192.168.4.1",
		"tcp_port":                    9999,
		"registration_endpoint":       "/internal/devices/register",
		"secret_handling":             "write to protected device storage; never log or commit the value",
	}, nil)
}

// deviceOTAStatus 查询单台设备的当前固件版本、目标版本、OTA 状态及最近一次下发指令的执行回执。
func (h *Handler) deviceOTAStatus(c *gin.Context) {
	if _, err := h.authorize(c); err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	deviceID := c.Param("device_id")
	// 左连接 device_commands 表关联最近一次 OTA 指令的执行状态与设备回报 payload。
	row := h.db.QueryRow(c.Request.Context(), `
		select d.id::text, d.device_code, coalesce(d.device_sn,''), d.hardware_model, d.firmware_channel,
		       coalesce(d.current_firmware_version,''), coalesce(d.current_firmware_version_code,0),
		       coalesce(d.target_firmware_release_id::text,''), coalesce(d.target_firmware_version,''),
		       coalesce(d.target_firmware_version_code,0), d.ota_status, coalesce(d.last_ota_command_id,''),
		       coalesce(d.last_ota_error_code,''), coalesce(d.last_ota_error_message,''),
		       coalesce(c.status,''), coalesce(c.response_payload,'{}'::jsonb), c.created_at, c.acked_at
		from backend.devices d
		left join backend.device_commands c on c.command_id=d.last_ota_command_id and c.deleted=false
		where d.id=$1 and d.deleted=false`, deviceID)
	var (
		devID, code, sn, hw, ch, curVer, tgtRel, tgtVer, ota, lastCmd, errCode, errMsg, cmdStatus string
		curCode, tgtCode                                                                          int
		responsePayload                                                                           []byte
		cmdCreated, cmdAcked                                                                      any
	)
	err := row.Scan(&devID, &code, &sn, &hw, &ch, &curVer, &curCode, &tgtRel, &tgtVer, &tgtCode, &ota, &lastCmd,
		&errCode, &errMsg, &cmdStatus, &responsePayload, &cmdCreated, &cmdAcked)
	if errors.Is(err, pgx.ErrNoRows) {
		httpx.JSON(c, nil, httpx.NotFound("DEVICE_NOT_FOUND"))
		return
	}
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	var payload map[string]any
	_ = jsonUnmarshal(responsePayload, &payload)
	httpx.JSON(c, gin.H{
		"device_id": devID, "device_code": code, "device_sn": sn,
		"hardware_model": hw, "firmware_channel": ch,
		"current_version": curVer, "current_version_code": curCode,
		"target_firmware_release_id": tgtRel, "target_version": tgtVer, "target_version_code": tgtCode,
		"ota_status": ota, "last_ota_command_id": lastCmd,
		"last_ota_error_code": errCode, "last_ota_error_message": errMsg,
		"command_status": cmdStatus, "response_payload": payload,
		"command_created_at": cmdCreated, "command_acked_at": cmdAcked,
	}, nil)
}

// startDeviceOTA 允许厂商测试人员对指定设备下发任意已发布固件版本（firmware_release_id）的 OTA 指令。
func (h *Handler) startDeviceOTA(c *gin.Context) {
	token, err := h.authorize(c)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	deviceID := c.Param("device_id")
	var body struct {
		FirmwareReleaseID string `json:"firmware_release_id"`
		Reason            string `json:"reason"`
	}
	// 同时兼容 JSON Body 与 Form 表单两种提交方式，方便脚本/curl 或管理界面调用。
	_ = c.ShouldBindJSON(&body)
	releaseID := strings.TrimSpace(body.FirmwareReleaseID)
	if releaseID == "" {
		releaseID = strings.TrimSpace(c.PostForm("firmware_release_id"))
	}
	if releaseID == "" {
		httpx.JSON(c, nil, httpx.InvalidParameter("FIRMWARE_RELEASE_ID_REQUIRED"))
		return
	}
	traceID := platform.TraceID(c.Request.Context())
	// 委托固件处理器执行型号/通道匹配校验、防并发 OTA 拦截与 MQTT 指令下发（source="vendor"）。
	result, err := h.fw.StartOTARelease(c.Request.Context(), deviceID, releaseID, "vendor", traceID)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	after, _ := json.Marshal(result)
	// 记录厂商定点 OTA 触发审计日志。
	if _, auditErr := h.db.Exec(c.Request.Context(), `
		insert into backend.admin_operation_audits
		  (id, actor_admin_id, action, target_type, target_id, reason, before_summary, after_summary, trace_id)
		values ($1,$2,'firmware.ota.vendor','device',$3,$4,'{}'::jsonb,$5::jsonb,$6)`,
		uuid.Must(uuid.NewV7()).String(), "vendor-token:"+token.id, deviceID, firstText(body.Reason, "vendor test OTA"), after, nullText(traceID)); auditErr != nil {
		slog.WarnContext(c.Request.Context(), "vendor OTA audit failed", "device_id", deviceID, "err", auditErr)
	}
	httpx.JSON(c, result, nil)
}

// tokenContext 保存校验通过的厂商令牌标识与名称，用于后续审计日志归因。
type tokenContext struct {
	id   string
	name string
}

// authorize 解析请求头中的 Bearer Token，并以哈希比对 `backend.vendor_test_tokens` 表，
// 验证令牌处于启用且未吊销状态后更新 `last_used_at` 时间戳。
func (h *Handler) authorize(c *gin.Context) (*tokenContext, error) {
	bearer := httpx.BearerToken(c.GetHeader("Authorization"))
	if bearer == "" {
		return nil, httpx.NotAuthorized("VENDOR_TOKEN_REQUIRED")
	}
	var id, name string
	// 对传入明文 Token 计算不可逆哈希后再查库，避免数据库泄露导致厂商令牌直接沦陷。
	err := h.db.QueryRow(c.Request.Context(), `
		select id::text, name
		from backend.vendor_test_tokens
		where token_hash=$1 and enabled=true and revoked_at is null and deleted=false
		limit 1`, auth.HashSecret(bearer)).Scan(&id, &name)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotAuthorized("VENDOR_TOKEN_INVALID")
	}
	if err != nil {
		return nil, err
	}
	// 轻量级活跃时间更新，更新失败记录告警但不阻断正常业务请求。
	if _, useErr := h.db.Exec(c.Request.Context(), `update backend.vendor_test_tokens set last_used_at=now(), updated_at=now() where id=$1`, id); useErr != nil {
		slog.WarnContext(c.Request.Context(), "vendor_test_tokens last_used_at update failed", "token_id", id, "err", useErr)
	}
	return &tokenContext{id: id, name: name}, nil
}

var (
	firstText = dbutil.FirstText
	nullText  = dbutil.NullText
)

// jsonUnmarshal 安全反序列化 JSON 字节切片，空切片时直接跳过以避免 "unexpected end of JSON input"。
func jsonUnmarshal(b []byte, out any) error {
	if len(b) == 0 {
		return nil
	}
	return json.Unmarshal(b, out)
}
