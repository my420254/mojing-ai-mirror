package media

import (
	"context"
	"fmt"
	"net/http"
	"strings"

	"mojing-backend/internal/httpx"
)

// CapturePrep holds the persisted media asset metadata and short-lived PUT target
// handed to a device executing capture_photo.
type CapturePrep struct {
	AssetID      string
	ObjectKey    string
	UploadURL    string
	UploadMethod string
	ContentType  string
}

func (h *Handler) UploadConfigured() bool {
	return h != nil && h.volc.Configured()
}

func (h *Handler) PresignCapturePut(objectKey, contentType string) (string, error) {
	if !h.UploadConfigured() {
		return "", httpx.Unavailable("CAPTURE_UPLOAD_PREPARE_UNAVAILABLE")
	}
	if strings.TrimSpace(contentType) == "" {
		contentType = "image/jpeg"
	}
	return h.presignedURL(http.MethodPut, objectKey, contentType)
}

func (h *Handler) PrepareHardwareCapture(ctx context.Context, userID, deviceID, commandUUID, commandID string) (*CapturePrep, error) {
	if !h.UploadConfigured() {
		return nil, httpx.Unavailable("CAPTURE_UPLOAD_PREPARE_UNAVAILABLE")
	}
	objectKey := fmt.Sprintf("hardware-captures/%s/%s.jpg", strings.TrimSpace(deviceID), strings.TrimSpace(commandID))
	contentType := "image/jpeg"
	uploadURL, err := h.presignedURL(http.MethodPut, objectKey, contentType)
	if err != nil {
		return nil, err
	}
	asset, err := h.insertAsset(ctx, assetInput{
		UserID:          userID,
		DeviceID:        deviceID,
		SourceCommandID: commandUUID,
		SourceType:      "hardware_capture",
		MediaType:       "image",
		ObjectKey:       objectKey,
		MimeType:        contentType,
		UploadStatus:    "uploading",
		AccessPolicy:    "owner_private",
	})
	if err != nil {
		return nil, err
	}
	assetID, _ := asset["asset_id"].(string)
	return &CapturePrep{
		AssetID:      assetID,
		ObjectKey:    objectKey,
		UploadURL:    uploadURL,
		UploadMethod: http.MethodPut,
		ContentType:  contentType,
	}, nil
}

func (h *Handler) MarkCaptureUploaded(ctx context.Context, commandUUID, assetID string, byteSize int64) error {
	cmdID := strings.TrimSpace(commandUUID)
	aid := strings.TrimSpace(assetID)
	if cmdID == "" && aid == "" {
		return nil
	}
	_, err := h.db.Exec(ctx, `
		update backend.media_assets
		set upload_status = 'uploaded',
		    uploaded_at = coalesce(uploaded_at, now()),
		    byte_size = coalesce(nullif($3, 0), byte_size),
		    updated_at = now()
		where deleted = false
		  and (
		    ($1 <> '' and source_command_id = $1::uuid)
		    or ($2 <> '' and id = $2::uuid)
		  )
	`, cmdID, aid, byteSize)
	return err
}
