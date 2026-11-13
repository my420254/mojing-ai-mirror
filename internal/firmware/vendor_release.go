package firmware

import (
	"context"
	"crypto/md5"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

const maxFirmwareArtifactBytes = 64 << 20

var safeArtifactSegment = regexp.MustCompile(`^[A-Za-z0-9._-]+$`)

// PublishArtifact uploads firmware bytes and inserts a release row (vendor upload).
func (h *Handler) PublishArtifact(ctx context.Context, req gin.H) (gin.H, error) {
	content, _ := req["artifact_content"].([]byte)
	if len(content) == 0 || len(content) > maxFirmwareArtifactBytes {
		return nil, httpx.InvalidParameter("FIRMWARE_FILE_SIZE_INVALID")
	}
	hardwareModel := firstNonEmpty(strField(req, "hardware_model"), "mojing_mirror_v1")
	channel := firstNonEmpty(strField(req, "firmware_channel"), "stable")
	versionName := strField(req, "version_name")
	versionCode := intField(req, "version_code")
	if versionCode <= 0 {
		return nil, httpx.InvalidParameter("FIRMWARE_RELEASE_INVALID")
	}
	filename := filepath.Base(strField(req, "filename"))
	if filename == "." || filename == "" {
		filename = "firmware.tar"
	}
	for _, segment := range []string{hardwareModel, channel, versionName, filename} {
		if !safeArtifactSegment.MatchString(segment) {
			return nil, httpx.InvalidParameter("FIRMWARE_RELEASE_INVALID")
		}
	}
	md5Sum, sha256Sum := md5.Sum(content), sha256.Sum256(content)
	md5Hex, sha256Hex := hex.EncodeToString(md5Sum[:]), hex.EncodeToString(sha256Sum[:])
	objectKey := strings.Join([]string{"firmware", hardwareModel, channel, versionName, sha256Hex[:12] + "-" + filename}, "/")
	store, err := h.firmwareStore()
	if err != nil {
		return nil, err
	}
	if err := store.put(ctx, objectKey, content); err != nil {
		return nil, httpx.Internal("FIRMWARE_UPLOAD_FAILED")
	}
	releaseID := uuid.NewString()
	artifactMediaAssetID := uuid.NewString()
	stableURL := stableFirmwareDownloadURL(h.cfg, releaseID)
	fileSize := int64(len(content))
	tx, err := h.pool.Begin(ctx)
	if err != nil {
		_ = store.delete(ctx, objectKey)
		return nil, err
	}
	defer tx.Rollback(ctx)
	if _, err := tx.Exec(ctx, `
		insert into backend.media_assets
		  (id, source_type, media_type, object_key, media_url, mime_type, byte_size, upload_status, access_policy, uploaded_at)
		values ($1,'firmware_release','firmware',$2,$3,'application/octet-stream',$4,'uploaded','public_read',now())`,
		artifactMediaAssetID, objectKey, stableURL, fileSize); err != nil {
		_ = store.delete(ctx, objectKey)
		return nil, err
	}
	setLatest := boolField(req, "set_latest")
	if _, err := tx.Exec(ctx, `
		insert into backend.firmware_releases
		  (id, device_type, hardware_model, firmware_channel, version_code, version_name,
		   artifact_object_key, artifact_media_asset_id, file_size_bytes, checksum_md5, checksum_sha256,
		   release_status, released_at, description, release_notes)
		values ($1,'mojing_mirror',$2,$3,$4,$5,$6,$7,$8,$9,$10,'released',now(),$11,$11)`,
		releaseID, hardwareModel, channel, versionCode, versionName, objectKey, artifactMediaAssetID,
		fileSize, md5Hex, sha256Hex, strField(req, "release_notes")); err != nil {
		_ = store.delete(ctx, objectKey)
		if strings.Contains(err.Error(), "uq_firmware_releases") {
			return nil, httpx.Business("FIRMWARE_RELEASE_CONFLICT")
		}
		return nil, err
	}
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
	if err := tx.Commit(ctx); err != nil {
		_ = store.delete(ctx, objectKey)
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

// StartOTARelease starts OTA for an explicit release (vendor / admin).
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
	if relHW, _ := release["hardware_model"].(string); relHW != "" && relHW != hw {
		return nil, httpx.Business("FIRMWARE_RELEASE_MODEL_MISMATCH")
	}
	if relCH, _ := release["firmware_channel"].(string); relCH != "" && relCH != ch {
		return nil, httpx.Business("FIRMWARE_RELEASE_CHANNEL_MISMATCH")
	}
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

func strField(m gin.H, key string) string {
	if v, ok := m[key]; ok {
		switch t := v.(type) {
		case string:
			return strings.TrimSpace(t)
		}
	}
	return ""
}

func intField(m gin.H, key string) int {
	if v, ok := m[key]; ok {
		switch t := v.(type) {
		case int:
			return t
		case int64:
			return int(t)
		case float64:
			return int(t)
		case string:
			var n int
			_, _ = fmt.Sscanf(strings.TrimSpace(t), "%d", &n)
			return n
		}
	}
	return 0
}

func boolField(m gin.H, key string) bool {
	if v, ok := m[key]; ok {
		switch t := v.(type) {
		case bool:
			return t
		}
	}
	return false
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}
