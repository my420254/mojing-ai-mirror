package media

import (
	"context"
	"fmt"
	"io"

	"github.com/google/uuid"

	"mojing-backend/internal/httpx"
)

// UploadUserImage streams an image to TOS and records backend.media_assets.
func (h *Handler) UploadUserImage(ctx context.Context, userID string, src io.Reader, size int64, sourceType, keyPrefix string) (string, error) {
	prepared, err := prepareStreamingImageUpload(src, size)
	if err != nil {
		return "", mapUploadPrepareErr(err)
	}
	client, err := h.tosClient()
	if err != nil {
		return "", err
	}
	objectKey := fmt.Sprintf("%s/%s/%s%s", keyPrefix, userID, uuid.NewString(), prepared.extension)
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
		_, _ = h.db.Exec(ctx, `
			update backend.media_assets
			set upload_status='failed', deleted=true, updated_at=now()
			where id=$1`, assetID)
		return "", httpx.Internal("MEDIA_UPLOAD_FAILED")
	}
	tag, err := h.db.Exec(ctx, `
		update backend.media_assets
		set upload_status='uploaded', uploaded_at=now(), updated_at=now()
		where id=$1 and upload_status='uploading' and deleted=false`, assetID)
	if err != nil {
		_ = client.Delete(ctx, objectKey)
		return "", err
	}
	if tag.RowsAffected() == 0 {
		_ = client.Delete(ctx, objectKey)
		return "", httpx.Internal("MEDIA_UPLOAD_FAILED")
	}
	url, _ := asset["media_url"].(string)
	return url, nil
}
