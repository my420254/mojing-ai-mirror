package media

import (
	"context"
	"fmt"
	"io"
	"log/slog"

	"github.com/google/uuid"

	"mojing-backend/internal/httpx"
)

// UploadUserImage streams an image to TOS and records backend.media_assets.
// UploadUserImage 实现 auth.AvatarUploader 接口，负责将用户头像流式校验并上传至火山引擎 TOS，同时维护数据库资产状态机：
// 1. 调用 prepareStreamingImageUpload 对图片流进行 512 字节魔数识别与 5 MiB 体积检查；
// 2. 插入 upload_status='uploading' 的占坑记录；
// 3. 调用 client.Put 流式写入 TOS：失败则将记录置为 failed 并软删除；
// 4. 成功后将数据库状态推进至 'uploaded'：若数据库更新失败或影响行数为 0，调用 client.Delete 回滚删除 TOS 对象；
// 5. 返回持久化稳定代理 URL（asset["media_url"]），供 auth 模块写入 backend.users.avatar_url。
func (h *Handler) UploadUserImage(ctx context.Context, userID string, src io.Reader, size int64, sourceType, keyPrefix string) (string, error) {
	prepared, err := prepareStreamingImageUpload(src, size)
	if err != nil {
		return "", mapUploadPrepareErr(err)
	}
	client, err := h.tosClient()
	if err != nil {
		return "", err
	}
	objectKey := fmt.Sprintf("%s/%s/%s%s", keyPrefix, userID, uuid.Must(uuid.NewV7()).String(), prepared.extension)
	asset, err := h.insertAsset(ctx, assetInput{
		UserID: userID, SourceType: sourceType, MediaType: "image",
		ObjectKey: objectKey, MimeType: prepared.mimeType, ByteSize: prepared.contentLength,
		UploadStatus: "uploading",
	})
	if err != nil {
		return "", err
	}
	assetID := asset["asset_id"].(string)
	if err = client.Put(ctx, objectKey, prepared.mimeType, prepared.contentLength, prepared.reader); err != nil {
		// 上传对象存储失败：标记占坑行失效并软删除
		if _, markErr := h.db.Exec(ctx, `
			update backend.media_assets
			set upload_status='failed', deleted=true, updated_at=now()
			where id=$1`, assetID); markErr != nil {
			slog.WarnContext(ctx, "media avatar upload rollback mark failed", "asset_id", assetID, "err", markErr)
		}
		return "", httpx.Internal("MEDIA_UPLOAD_FAILED")
	}
	tag, err := h.db.Exec(ctx, `
		update backend.media_assets
		set upload_status='uploaded', uploaded_at=now(), updated_at=now()
		where id=$1 and upload_status='uploading' and deleted=false`, assetID)
	if err != nil {
		// DB 推进失败时补偿删除 TOS 文件，防止孤儿对象产生
		if delErr := client.Delete(ctx, objectKey); delErr != nil {
			slog.WarnContext(ctx, "media avatar upload rollback TOS delete failed", "asset_id", assetID, "object_key", objectKey, "err", delErr)
		}
		return "", err
	}
	if tag.RowsAffected() == 0 {
		if delErr := client.Delete(ctx, objectKey); delErr != nil {
			slog.WarnContext(ctx, "media avatar upload zero-rows TOS delete failed", "asset_id", assetID, "object_key", objectKey, "err", delErr)
		}
		return "", httpx.Internal("MEDIA_UPLOAD_FAILED")
	}
	url, _ := asset["media_url"].(string)
	return url, nil
}
