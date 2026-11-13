// Package media serves /api/mojing/media/assets: presigned uploads, direct
// multipart upload, metadata reads, and upload completion against TOS.
package media

import (
	"context"
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
)

const (
	maxAppMediaUploadBytes = 5 * 1024 * 1024
	defaultUploadPresign   = 120
	defaultDownloadPresign = 300
)

type Handler struct {
	db     *pgxpool.Pool
	volc   config.VolcTOS
	stable string
}

func NewHandler(db *pgxpool.Pool, cfg config.Config) *Handler {
	return &Handler{db: db, volc: cfg.VolcTOS, stable: cfg.Runtime.StableMediaBaseURL}
}

func (h *Handler) Register(g *gin.RouterGroup) {
	g.POST("/media/assets", h.create)
	g.POST("/media/assets/upload", h.upload)
	g.GET("/media/assets/:asset_id", h.get)
	g.POST("/media/assets/:asset_id/complete", h.complete)
}

type createBody struct {
	DeviceID   string `json:"device_id"`
	SourceType string `json:"source_type"`
	MediaType  string `json:"media_type"`
	ObjectKey  string `json:"object_key"`
	MimeType   string `json:"mime_type"`
	ByteSize   int64  `json:"byte_size"`
	Quality    string `json:"quality"`
}

type assetURI struct {
	AssetID string `uri:"asset_id" binding:"notblank"`
}

func (h *Handler) create(c *gin.Context) {
	var body createBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := auth.Current(c)
	ctx := c.Request.Context()
	if body.DeviceID != "" {
		if err := h.ensureDeviceBound(ctx, user.UserID, body.DeviceID); err != nil {
			httpx.AppJSON(c, nil, err)
			return
		}
	}
	sourceType := firstText(body.SourceType, "app_upload")
	mediaType := firstText(body.MediaType, "image")
	objectKey := strings.TrimSpace(body.ObjectKey)
	if objectKey == "" {
		objectKey = "uploads/" + user.UserID + "/" + uuid.NewString()
	}
	mimeType := firstText(body.MimeType, "application/octet-stream")
	uploadURL, err := h.presignedURL(http.MethodPut, objectKey, mimeType)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	asset, err := h.insertAsset(ctx, assetInput{
		UserID: user.UserID, DeviceID: body.DeviceID, SourceType: sourceType, MediaType: mediaType,
		ObjectKey: objectKey, MimeType: mimeType, ByteSize: body.ByteSize, Quality: body.Quality,
		UploadStatus: "uploading",
	})
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{"asset": asset, "upload_url": uploadURL, "stable_url": asset["media_url"]}, nil)
}

func (h *Handler) upload(c *gin.Context) {
	user := auth.Current(c)
	ctx := c.Request.Context()
	file, header, err := c.Request.FormFile("file")
	if err != nil {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("MEDIA_FILE_REQUIRED"))
		return
	}
	defer file.Close()
	prepared, err := prepareStreamingImageUpload(file, header.Size)
	if err != nil {
		httpx.AppJSON(c, nil, mapUploadPrepareErr(err))
		return
	}
	sourceType := firstText(c.PostForm("source_type"), "app_chat_upload")
	objectKey := "app-chat/" + user.UserID + "/" + uuid.NewString() + prepared.extension
	client, err := h.tosClient()
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	asset, err := h.insertAsset(ctx, assetInput{
		UserID: user.UserID, SourceType: sourceType, MediaType: "image",
		ObjectKey: objectKey, MimeType: prepared.mimeType, ByteSize: prepared.contentLength,
		UploadStatus: "uploading",
	})
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	assetID := asset["asset_id"].(string)
	if err = client.Put(ctx, objectKey, prepared.mimeType, prepared.contentLength, prepared.reader); err != nil {
		_, _ = h.db.Exec(ctx, `
			update backend.media_assets
			set upload_status='failed', deleted=true, updated_at=now()
			where id=$1`, assetID)
		httpx.AppJSON(c, nil, httpx.Internal("MEDIA_UPLOAD_FAILED"))
		return
	}
	tag, err := h.db.Exec(ctx, `
		update backend.media_assets
		set upload_status='uploaded', uploaded_at=now(), updated_at=now()
		where id=$1 and upload_status='uploading' and deleted=false`, assetID)
	if err != nil {
		_ = client.Delete(ctx, objectKey)
		httpx.AppJSON(c, nil, err)
		return
	}
	if tag.RowsAffected() == 0 {
		_ = client.Delete(ctx, objectKey)
		httpx.AppJSON(c, nil, httpx.Internal("MEDIA_UPLOAD_FAILED"))
		return
	}
	asset["upload_status"] = "uploaded"
	httpx.AppJSON(c, gin.H{"asset": asset, "stable_url": asset["media_url"]}, nil)
}

func (h *Handler) get(c *gin.Context) {
	var uri assetURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	asset, err := h.loadAsset(c.Request.Context(), uri.AssetID)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if owner, _ := asset["user_id"].(string); owner != "" && owner != auth.Current(c).UserID {
		httpx.AppJSON(c, nil, httpx.NotAuthorized("MEDIA_FORBIDDEN"))
		return
	}
	httpx.AppJSON(c, asset, nil)
}

func (h *Handler) complete(c *gin.Context) {
	var uri assetURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := auth.Current(c)
	ctx := c.Request.Context()
	asset, err := h.loadAsset(ctx, uri.AssetID)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if owner, _ := asset["user_id"].(string); owner != user.UserID {
		httpx.AppJSON(c, nil, httpx.NotAuthorized("MEDIA_FORBIDDEN"))
		return
	}
	if _, err = h.db.Exec(ctx, `
		update backend.media_assets
		set upload_status='uploaded', uploaded_at=coalesce(uploaded_at,now()), updated_at=now()
		where id=$1 and user_id=$2::uuid and deleted=false`, uri.AssetID, user.UserID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	downloadURL, err := h.downloadURL(ctx, asset)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{
		"asset_id":      uri.AssetID,
		"stable_url":    asset["media_url"],
		"download_url":  downloadURL,
		"upload_status": "uploaded",
	}, nil)
}

func (h *Handler) ensureDeviceBound(ctx context.Context, userID, deviceID string) error {
	var one int
	err := h.db.QueryRow(ctx, `
		select 1 from backend.user_device_bindings
		where user_id = $1 and device_id = $2 and status = 'active' and deleted = false`, userID, deviceID).Scan(&one)
	if err == pgx.ErrNoRows {
		return httpx.NotFound("DEVICE_NOT_BOUND")
	}
	return err
}

func (h *Handler) downloadURL(ctx context.Context, asset map[string]any) (string, error) {
	if asset["upload_status"] != "uploaded" {
		return "", httpx.NotFound("MEDIA_NOT_READY")
	}
	key, _ := asset["object_key"].(string)
	return h.presignedURL(http.MethodGet, key, "")
}

func mapUploadPrepareErr(err error) error {
	switch err {
	case errFileTooLarge:
		return httpx.InvalidParameter("MEDIA_FILE_TOO_LARGE")
	case errUnsupportedImage:
		return httpx.InvalidParameter("MEDIA_IMAGE_FORMAT_UNSUPPORTED")
	case errEmptyUpload:
		return httpx.InvalidParameter("MEDIA_FILE_REQUIRED")
	default:
		return err
	}
}

// Asset loads a media asset by id for other packages (chat send).
func (h *Handler) Asset(ctx context.Context, assetID string) (map[string]any, error) {
	return h.loadAsset(ctx, assetID)
}

// DownloadURL returns a short-lived signed GET URL for an uploaded asset.
func (h *Handler) DownloadURL(ctx context.Context, asset map[string]any) (string, error) {
	return h.downloadURL(ctx, asset)
}

func firstText(values ...string) string {
	for _, v := range values {
		if v = strings.TrimSpace(v); v != "" {
			return v
		}
	}
	return ""
}
