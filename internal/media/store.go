package media

import (
	"context"
	"strings"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

type assetInput struct {
	UserID, DeviceID, SourceCommandID string
	SourceType, MediaType, ObjectKey  string
	MimeType, Quality                 string
	ByteSize                          int64
	UploadStatus, AccessPolicy        string
}

func (h *Handler) stableURL(assetID string) string {
	base := strings.TrimRight(strings.TrimSpace(h.stable), "/")
	if base == "" {
		base = "http://127.0.0.1:18082/media/assets"
	}
	return base + "/" + assetID
}

func (h *Handler) insertAsset(ctx context.Context, in assetInput) (map[string]any, error) {
	assetID := uuid.NewString()
	if in.UploadStatus == "" {
		in.UploadStatus = "uploaded"
	}
	policy := in.AccessPolicy
	if policy == "" {
		policy = "owner_private"
	}
	mediaURL := h.stableURL(assetID)
	_, err := h.db.Exec(ctx, `
		insert into backend.media_assets
		  (id, user_id, device_id, source_command_id, source_type, media_type, object_key, media_url,
		   mime_type, byte_size, quality, upload_status, access_policy, uploaded_at)
		values ($1,$2::uuid,$3::uuid,$4::uuid,$5,$6,$7,$8,$9,$10,$11,$12,$13,
		        case when $12 = 'uploaded' then now() else null end)`,
		assetID, nullUUID(in.UserID), nullUUID(in.DeviceID), nullUUID(in.SourceCommandID),
		in.SourceType, in.MediaType, in.ObjectKey, mediaURL, nullText(in.MimeType),
		nullPositive(in.ByteSize), nullText(in.Quality), in.UploadStatus, policy)
	if err != nil {
		return nil, err
	}
	return h.assetMap(assetID, in, mediaURL, policy), nil
}

func (h *Handler) loadAsset(ctx context.Context, assetID string) (map[string]any, error) {
	row := h.db.QueryRow(ctx, `
		select user_id::text, device_id::text, source_command_id::text,
		       source_type, media_type, object_key, media_url, mime_type, byte_size,
		       upload_status, access_policy
		from backend.media_assets
		where id = $1 and deleted = false`, assetID)
	var (
		userID, deviceID, commandID        string
		sourceType, mediaType, objectKey   string
		mediaURL, mimeType, upload, policy string
		byteSize                           *int64
	)
	err := row.Scan(&userID, &deviceID, &commandID, &sourceType, &mediaType,
		&objectKey, &mediaURL, &mimeType, &byteSize, &upload, &policy)
	if err == pgx.ErrNoRows {
		return nil, httpx.NotFound("MEDIA_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	asset := map[string]any{
		"asset_id": assetID, "user_id": userID, "device_id": deviceID,
		"source_command_id": commandID, "source_type": sourceType, "media_type": mediaType,
		"object_key": objectKey, "media_url": mediaURL, "mime_type": mimeType,
		"upload_status": upload, "access_policy": policy,
	}
	if byteSize != nil && *byteSize > 0 {
		asset["byte_size"] = *byteSize
	}
	return asset, nil
}

func (h *Handler) assetMap(assetID string, in assetInput, mediaURL, policy string) map[string]any {
	m := map[string]any{
		"asset_id": assetID, "user_id": in.UserID, "source_type": in.SourceType,
		"media_type": in.MediaType, "object_key": in.ObjectKey, "media_url": mediaURL,
		"upload_status": in.UploadStatus, "access_policy": policy,
	}
	if in.DeviceID != "" {
		m["device_id"] = in.DeviceID
	}
	if in.MimeType != "" {
		m["mime_type"] = in.MimeType
	}
	if in.ByteSize > 0 {
		m["byte_size"] = in.ByteSize
	}
	if in.Quality != "" {
		m["quality"] = in.Quality
	}
	return m
}

func nullUUID(id string) any {
	if strings.TrimSpace(id) == "" {
		return nil
	}
	return id
}

func nullText(s string) any {
	if strings.TrimSpace(s) == "" {
		return nil
	}
	return s
}

func nullPositive(n int64) any {
	if n <= 0 {
		return nil
	}
	return n
}
