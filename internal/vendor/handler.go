// Package vendor serves /vendor/mojing/* factory and firmware test APIs.
package vendor

import (
	"encoding/json"
	"errors"
	"io"
	"strconv"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/device"
	"mojing-backend/internal/firmware"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

const maxFirmwareUploadBytes = 64 << 20

type Handler struct {
	db  *pgxpool.Pool
	fw  *firmware.Handler
	cfg config.Config
}

func New(db *pgxpool.Pool, fw *firmware.Handler, _ *device.Handler, cfg config.Config) *Handler {
	return &Handler{db: db, fw: fw, cfg: cfg}
}

func (h *Handler) Register(r gin.IRouter) {
	g := r.Group("/vendor/mojing")
	g.GET("/firmware/releases", h.listFirmwareReleases)
	g.POST("/firmware/releases", h.publishFirmwareRelease)
	g.GET("/factory/bootstrap", h.factoryBootstrap)
	g.GET("/devices/:device_id/ota", h.deviceOTAStatus)
	g.POST("/devices/:device_id/firmware/ota", h.startDeviceOTA)
}

func (h *Handler) listFirmwareReleases(c *gin.Context) {
	if _, err := h.authorize(c); err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	hw := strings.TrimSpace(c.Query("hardware_model"))
	ch := strings.TrimSpace(c.Query("firmware_channel"))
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

func (h *Handler) publishFirmwareRelease(c *gin.Context) {
	token, err := h.authorize(c)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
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
	content, err := io.ReadAll(io.LimitReader(opened, maxFirmwareUploadBytes+1))
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	if len(content) == 0 || len(content) > maxFirmwareUploadBytes {
		httpx.JSON(c, nil, httpx.InvalidParameter("FIRMWARE_FILE_SIZE_INVALID"))
		return
	}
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
	release, err := h.fw.PublishArtifact(c.Request.Context(), req)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	releaseID, _ := release["release_id"].(string)
	after, _ := json.Marshal(release)
	_, _ = h.db.Exec(c.Request.Context(), `
		insert into backend.admin_operation_audits
		  (id, actor_admin_id, action, target_type, target_id, reason, before_summary, after_summary, trace_id)
		values ($1,$2,'firmware.release.publish.vendor','firmware_release',$3,$4,'{}'::jsonb,$5::jsonb,$6)`,
		uuid.NewString(), "vendor-token:"+token.id, releaseID,
		firstText(c.PostForm("reason"), "vendor firmware upload"),
		after, nullText(platform.TraceID(c.Request.Context())))
	httpx.JSON(c, release, nil)
}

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
	_, auditErr := h.db.Exec(c.Request.Context(), `
		insert into backend.admin_operation_audits
		  (id, actor_admin_id, action, target_type, target_id, reason, before_summary, after_summary)
		values ($1,$2,'factory.bootstrap.read','factory','device-registration',
		        'vendor fetched factory test bootstrap','{}'::jsonb,
		        jsonb_build_object('registration_secret_delivered',true,'secret_value_logged',false))`,
		uuid.NewString(), "vendor-token:"+token.id)
	if auditErr != nil {
		httpx.JSON(c, nil, httpx.Business("FACTORY_BOOTSTRAP_AUDIT_FAILED"))
		return
	}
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

func (h *Handler) deviceOTAStatus(c *gin.Context) {
	if _, err := h.authorize(c); err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	deviceID := c.Param("device_id")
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
	result, err := h.fw.StartOTARelease(c.Request.Context(), deviceID, releaseID, "vendor", traceID)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	after, _ := json.Marshal(result)
	_, _ = h.db.Exec(c.Request.Context(), `
		insert into backend.admin_operation_audits
		  (id, actor_admin_id, action, target_type, target_id, reason, before_summary, after_summary, trace_id)
		values ($1,$2,'firmware.ota.vendor','device',$3,$4,'{}'::jsonb,$5::jsonb,$6)`,
		uuid.NewString(), "vendor-token:"+token.id, deviceID, firstText(body.Reason, "vendor test OTA"), after, nullText(traceID))
	httpx.JSON(c, result, nil)
}

type tokenContext struct {
	id   string
	name string
}

func (h *Handler) authorize(c *gin.Context) (*tokenContext, error) {
	bearer := httpx.BearerToken(c.GetHeader("Authorization"))
	if bearer == "" {
		return nil, httpx.NotAuthorized("VENDOR_TOKEN_REQUIRED")
	}
	var id, name string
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
	_, _ = h.db.Exec(c.Request.Context(), `update backend.vendor_test_tokens set last_used_at=now(), updated_at=now() where id=$1`, id)
	return &tokenContext{id: id, name: name}, nil
}

func firstText(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}

func nullText(s string) any {
	if strings.TrimSpace(s) == "" {
		return nil
	}
	return s
}

func jsonUnmarshal(b []byte, out any) error {
	if len(b) == 0 {
		return nil
	}
	return json.Unmarshal(b, out)
}
