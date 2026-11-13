package firmware

import (
	"context"
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

// RegisterPublic mounts the stable firmware download redirect.
func (h *Handler) RegisterPublic(r gin.IRoutes) {
	r.GET("/api/mojing/firmware/releases/:release_id/download", h.downloadRelease)
}

func (h *Handler) downloadRelease(c *gin.Context) {
	target, err := h.FirmwareDownloadURL(c.Request.Context(), c.Param("release_id"))
	if err != nil {
		c.String(http.StatusNotFound, "firmware release not found")
		return
	}
	c.Redirect(http.StatusFound, target)
}

// FirmwareDownloadURL presigns a GET URL for a released firmware artifact.
func (h *Handler) FirmwareDownloadURL(ctx context.Context, releaseID string) (string, error) {
	releaseID = strings.TrimSpace(releaseID)
	if releaseID == "" {
		return "", httpx.NotFound("FIRMWARE_RELEASE_NOT_FOUND")
	}
	var objectKey string
	err := h.pool.QueryRow(ctx, `
		select fr.artifact_object_key
		from backend.firmware_releases fr
		left join backend.media_assets ma on ma.id=fr.artifact_media_asset_id and ma.deleted=false
		where fr.id=$1 and fr.release_status='released' and fr.deleted=false
		  and (fr.artifact_media_asset_id is null or ma.upload_status='uploaded')
	`, releaseID).Scan(&objectKey)
	if err == pgx.ErrNoRows {
		return "", httpx.NotFound("FIRMWARE_RELEASE_NOT_FOUND")
	}
	if err != nil {
		return "", err
	}
	return h.firmwarePresignGET(objectKey)
}
