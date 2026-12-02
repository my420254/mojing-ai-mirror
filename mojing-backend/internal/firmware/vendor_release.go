package firmware

import (
	"context"
	"crypto/md5"
	"crypto/sha256"
	"encoding/hex"
	"log/slog"
	"mojing-backend/internal/dbutil"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

// maxFirmwareArtifactBytes 限制单个固件制品的最大体积为 64 MiB，防止超大文件上传耗尽内存与存储带宽。
const maxFirmwareArtifactBytes = 64 << 20

// safeArtifactSegment 校验用于拼接 TOS 对象键的路径片段（型号/通道/版本名/文件名），
// 仅允许字母、数字、点、下划线和短横线，彻底杜绝 `../` 路径穿越与非法 URL 字符。
var safeArtifactSegment = regexp.MustCompile(`^[A-Za-z0-9._-]+$`)

// PublishArtifact 上传固件二进制包到火山引擎 TOS，并在同一数据库事务中创建 media_assets 与 firmware_releases 记录。
// 主要由厂商测试后台（internal/vendor）在发布固件时调用。
//
// 补偿事务（Saga / Best-effort Rollback）设计：
//   - 先上传字节流到 TOS（避免在 DB 事务持有锁期间进行慢速网络 I/O）；
//   - 若后续开启 DB 事务、插入表或 Commit 任一步失败，立即调用 `store.delete(ctx, objectKey)` 清理 TOS 孤儿文件。
func (h *Handler) PublishArtifact(ctx context.Context, req gin.H) (gin.H, error) {
	content, _ := req["artifact_content"].([]byte)
	// 校验文件非空且未超过 64 MiB 上限。
	if len(content) == 0 || len(content) > maxFirmwareArtifactBytes {
		return nil, httpx.InvalidParameter("FIRMWARE_FILE_SIZE_INVALID")
	}
	// 硬件型号与发布通道若未传则分别采用默认主型号 mojing_mirror_v1 与 stable 通道。
	hardwareModel := dbutil.FirstText(strField(req, "hardware_model"), "mojing_mirror_v1")
	channel := dbutil.FirstText(strField(req, "firmware_channel"), "stable")
	versionName := strField(req, "version_name")
	versionCode := intField(req, "version_code")
	// 整型版本号必须为正整数，确保后续升级比较逻辑（latestCode > currentCode）成立。
	if versionCode <= 0 {
		return nil, httpx.InvalidParameter("FIRMWARE_RELEASE_INVALID")
	}
	// 提取纯文件名（去除客户端可能传入的本地目录路径），空或 "." 时兜底为 firmware.tar。
	filename := filepath.Base(strField(req, "filename"))
	if filename == "." || filename == "" {
		filename = "firmware.tar"
	}
	// 对所有参与拼接对象键的路径段做安全正则白名单校验（其中 versionName 不能为空）。
	for _, segment := range []string{hardwareModel, channel, versionName, filename} {
		if !safeArtifactSegment.MatchString(segment) {
			return nil, httpx.InvalidParameter("FIRMWARE_RELEASE_INVALID")
		}
	}
	// 同时计算 MD5（兼容旧设备固件校验）与 SHA-256（高强度完整性校验及去重前缀）。
	md5Sum, sha256Sum := md5.Sum(content), sha256.Sum256(content)
	md5Hex, sha256Hex := hex.EncodeToString(md5Sum[:]), hex.EncodeToString(sha256Sum[:])
	// 构造确定性层次化 TOS 对象键：`firmware/<model>/<channel>/<version>/<sha256前12位>-<filename>`，防止同名文件覆盖。
	objectKey := strings.Join([]string{"firmware", hardwareModel, channel, versionName, sha256Hex[:12] + "-" + filename}, "/")
	store, err := h.firmwareStore()
	if err != nil {
		return nil, err
	}
	// 第一阶段：上传固件制品到 TOS 对象存储。
	if err := store.put(ctx, objectKey, content); err != nil {
		return nil, httpx.Internal("FIRMWARE_UPLOAD_FAILED")
	}
	releaseID := uuid.Must(uuid.NewV7()).String()
	artifactMediaAssetID := uuid.Must(uuid.NewV7()).String()
	stableURL := stableFirmwareDownloadURL(h.cfg, releaseID)
	fileSize := int64(len(content))
	// 第二阶段：开启 PostgreSQL 事务写入媒体资产与固件发布元数据；失败时删除已上传的 TOS 对象。
	tx, err := h.pool.Begin(ctx)
	if err != nil {
		if delErr := store.delete(ctx, objectKey); delErr != nil {
			slog.WarnContext(ctx, "firmware artifact rollback delete failed", "object_key", objectKey, "err", delErr)
		}
		return nil, err
	}
	// defer Rollback 在 Commit 成功后是空操作，在提前 return 时自动回滚未提交事务。
	defer tx.Rollback(ctx)
	// 先写入 media_assets 记录（外键引用前提），状态直接标记为 uploaded。
	if _, err := tx.Exec(ctx, `
		insert into backend.media_assets
		  (id, source_type, media_type, object_key, media_url, mime_type, byte_size, upload_status, access_policy, uploaded_at)
		values ($1,'firmware_release','firmware',$2,$3,'application/octet-stream',$4,'uploaded','public_read',now())`,
		artifactMediaAssetID, objectKey, stableURL, fileSize); err != nil {
		if delErr := store.delete(ctx, objectKey); delErr != nil {
			slog.WarnContext(ctx, "firmware artifact rollback delete failed", "object_key", objectKey, "err", delErr)
		}
		return nil, err
	}
	setLatest := boolField(req, "set_latest")
	// 写入 firmware_releases 表，初始 release_status 为 released。
	if _, err := tx.Exec(ctx, `
		insert into backend.firmware_releases
		  (id, device_type, hardware_model, firmware_channel, version_code, version_name,
		   artifact_object_key, artifact_media_asset_id, file_size_bytes, checksum_md5, checksum_sha256,
		   release_status, released_at, description, release_notes)
		values ($1,'mojing_mirror',$2,$3,$4,$5,$6,$7,$8,$9,$10,'released',now(),$11,$11)`,
		releaseID, hardwareModel, channel, versionCode, versionName, objectKey, artifactMediaAssetID,
		fileSize, md5Hex, sha256Hex, strField(req, "release_notes")); err != nil {
		if delErr := store.delete(ctx, objectKey); delErr != nil {
			slog.WarnContext(ctx, "firmware artifact rollback delete failed", "object_key", objectKey, "err", delErr)
		}
		// 捕获同一型号+通道+版本号的唯一索引冲突（uq_firmware_releases），转换为语义化业务错误码。
		if strings.Contains(err.Error(), "uq_firmware_releases") {
			return nil, httpx.Business("FIRMWARE_RELEASE_CONFLICT")
		}
		return nil, err
	}
	// 若调用方要求将本次版本设为最新（set_latest=true），在同一事务内原子切换 is_latest 标记，
	// 先将旧的最新版本置 false，再将新版本置 true，避免唯一约束冲突或并发窗口期出现零个最新版本。
	if setLatest {
		if _, err := tx.Exec(ctx, `
			update backend.firmware_releases
			set is_latest=false, updated_at=now()
			where hardware_model=$1 and firmware_channel=$2 and deleted=false and is_latest=true`,
			hardwareModel, channel); err != nil {
			return nil, err
		}
		if _, err := tx.Exec(ctx, `update backend.firmware_releases set is_latest=true, updated_at=now() where id=$1`, releaseID); err != nil {
			return nil, err
		}
	}
	// 提交事务；若提交失败则补偿删除 TOS 对象。
	if err := tx.Commit(ctx); err != nil {
		if delErr := store.delete(ctx, objectKey); delErr != nil {
			slog.WarnContext(ctx, "firmware artifact rollback delete failed", "object_key", objectKey, "err", delErr)
		}
		return nil, err
	}
	return gin.H{
		"release_id": releaseID, "firmware_release_id": releaseID,
		"hardware_model": hardwareModel, "firmware_channel": channel,
		"version_code": versionCode, "version_name": versionName,
		"release_status": "released", "is_latest": setLatest,
		"artifact_object_key": objectKey, "artifact_media_asset_id": artifactMediaAssetID,
		"file_size": len(content), "file_md5": md5Hex, "checksum_sha256": sha256Hex,
		"download_url": stableFirmwareDownloadURL(h.cfg, releaseID),
	}, nil
}

// StartOTARelease 允许厂商/管理端指定具体的 releaseID 为某台设备触发 OTA 升级（绕过 is_latest 限制，支持灰度/回滚/定点测试）。
//
// 校验逻辑：
//  1. 校验设备存在；
//  2. 校验固件版本存在且为 released 状态；
//  3. 强制校验固件与设备的 hardware_model 及 firmware_channel 一致，防止跨型号刷机变砖；
//  4. 查询设备当前活跃绑定用户（若有）作为指令关联 userID，若设备尚未绑定用户也允许产线空 userID 测试升级。
func (h *Handler) StartOTARelease(ctx context.Context, deviceID, releaseID, source, traceID string) (gin.H, error) {
	deviceID, releaseID = strings.TrimSpace(deviceID), strings.TrimSpace(releaseID)
	if releaseID == "" {
		return nil, httpx.InvalidParameter("FIRMWARE_RELEASE_ID_REQUIRED")
	}
	var hw, ch string
	err := h.pool.QueryRow(ctx, `
		select hardware_model, firmware_channel
		from backend.devices where id=$1 and deleted=false`, deviceID).Scan(&hw, &ch)
	if err == pgx.ErrNoRows {
		return nil, httpx.NotFound("DEVICE_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	release, err := h.queryReleaseByID(ctx, releaseID)
	if err != nil {
		return nil, err
	}
	// 硬件型号与固件通道强匹配校验，防止将错误型号固件刷入设备。
	if relHW, _ := release["hardware_model"].(string); relHW != "" && relHW != hw {
		return nil, httpx.Business("FIRMWARE_RELEASE_MODEL_MISMATCH")
	}
	if relCH, _ := release["firmware_channel"].(string); relCH != "" && relCH != ch {
		return nil, httpx.Business("FIRMWARE_RELEASE_CHANNEL_MISMATCH")
	}
	// 尝试查找设备最近一个活跃绑定的用户 ID（产线未绑定设备时允许为空字符串）。
	userID := ""
	err = h.pool.QueryRow(ctx, `
		select user_id::text from backend.user_device_bindings
		where device_id=$1 and status='active' and deleted=false
		order by created_at desc limit 1`, deviceID).Scan(&userID)
	if err != nil && err != pgx.ErrNoRows {
		return nil, err
	}
	if source == "" {
		source = "vendor"
	}
	return h.startOTAForRelease(ctx, deviceID, userID, release, traceID, source)
}

// queryReleaseByID 按主键 ID 查询已发布（released）且未删除的固件版本信息。
func (h *Handler) queryReleaseByID(ctx context.Context, releaseID string) (gin.H, error) {
	var (
		hw, ch, versionName, artifactKey, artifactAssetID string
		versionCode                                       int
		fileSize                                          *int64
		checksumMD5, checksumSHA256, releaseNotes         string
	)
	err := h.pool.QueryRow(ctx, `
		select fr.id::text, fr.hardware_model, fr.firmware_channel, fr.version_code, fr.version_name,
		       fr.artifact_object_key, coalesce(fr.artifact_media_asset_id::text,''),
		       fr.file_size_bytes, coalesce(fr.checksum_md5,''), coalesce(fr.checksum_sha256,''),
		       coalesce(fr.release_notes, fr.description, '')
		from backend.firmware_releases fr
		where fr.id=$1 and fr.release_status='released' and fr.deleted=false`,
		releaseID).Scan(&releaseID, &hw, &ch, &versionCode, &versionName, &artifactKey, &artifactAssetID,
		&fileSize, &checksumMD5, &checksumSHA256, &releaseNotes)
	if err == pgx.ErrNoRows {
		return nil, httpx.NotFound("FIRMWARE_RELEASE_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	return releaseMap(h.cfg, releaseID, hw, ch, versionCode, versionName, artifactKey, artifactAssetID, fileSize, checksumMD5, checksumSHA256, releaseNotes), nil
}

// strField 安全读取 gin.H 中的字符串字段并去除首尾空白。
func strField(m gin.H, key string) string {
	return dbutil.StringField(map[string]any(m), key)
}

// intField 安全读取 gin.H 中的整数字段，兼容 int/int64/float64（JSON 默认数字类型）及数字字符串。
func intField(m gin.H, key string) int {
	return int(dbutil.Int64Field(map[string]any(m), key))
}

// boolField 安全读取 gin.H 中的布尔字段，不存在或类型不匹配时返回 false。
func boolField(m gin.H, key string) bool {
	if v, ok := m[key]; ok {
		switch t := v.(type) {
		case bool:
			return t
		}
	}
	return false
}
