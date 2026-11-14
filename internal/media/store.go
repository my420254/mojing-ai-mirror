package media

import (
	"context"
	"strings"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

// assetInput 封装向 backend.media_assets 插入一条媒体资产元数据所需的入参。
type assetInput struct {
	UserID, DeviceID, SourceCommandID string // 归属用户 ID、可选硬件设备 ID、可选关联拍照指令 UUID
	SourceType, MediaType, ObjectKey  string // 业务来源（如 app_upload/user_avatar/hardware_capture）、媒体类型与 TOS 对象键
	MimeType, Quality                 string // MIME 类型与可选画质标记
	ByteSize                          int64  // 字节数（<=0 时落库为 SQL NULL）
	UploadStatus, AccessPolicy        string // 上传状态（uploading/uploaded/failed）与访问策略（默认 owner_private）
}

// stableURL 生成媒体资产对外持久化的稳定代理 URL（形如 <StableMediaBaseURL>/<asset_id>）。
// 当未配置 StableMediaBaseURL 时回退到本地默认端口地址 http://127.0.0.1:18082/media/assets。
func (h *Handler) stableURL(assetID string) string {
	base := strings.TrimRight(strings.TrimSpace(h.stable), "/")
	if base == "" {
		base = "http://127.0.0.1:18082/media/assets"
	}
	return base + "/" + assetID
}

// insertAsset 生成新的 UUID 作为 asset_id，计算其稳定 URL，并将记录写入 backend.media_assets；
// 若初始状态即为 'uploaded' 则同时填充 uploaded_at=now()，否则保持 NULL 等待后续完成回调填充。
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

// loadAsset 按 assetID 从 backend.media_assets 查询未软删的资产元数据并组装为统一的响应 map。
// 未命中时统一映射为 httpx.NotFound("MEDIA_NOT_FOUND")。
func (h *Handler) loadAsset(ctx context.Context, assetID string) (map[string]any, error) {
	row := h.db.QueryRow(ctx, `
		select coalesce(user_id::text,''), coalesce(device_id::text,''), coalesce(source_command_id::text,''),
		       coalesce(source_type,''), coalesce(media_type,''), coalesce(object_key,''),
		       coalesce(media_url,''), coalesce(mime_type,''), byte_size,
		       coalesce(upload_status,''), coalesce(access_policy,'')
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

// assetMap 将插入成功后的 assetInput 组装为内存响应 map，跳过空的可选字段以保持 JSON 响应紧凑。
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

// nullUUID 将空 UUID 字符串转为 nil 以便 PostgreSQL $n::uuid 参数接收 SQL NULL。
func nullUUID(id string) any {
	if strings.TrimSpace(id) == "" {
		return nil
	}
	return id
}

// nullText 将空白文本转为 nil 以便写入 SQL NULL。
func nullText(s string) any {
	if strings.TrimSpace(s) == "" {
		return nil
	}
	return s
}

// nullPositive 仅保留严格大于 0 的整数，否则转为 SQL NULL。
func nullPositive(n int64) any {
	if n <= 0 {
		return nil
	}
	return n
}
