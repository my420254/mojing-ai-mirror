package media

import (
	"net/http"

	"github.com/gin-gonic/gin"
)

// RegisterPublic mounts stable-URL redirects served without app auth.
func (h *Handler) RegisterPublic(r gin.IRoutes) {
	r.GET("/media/assets/:asset_id", h.redirectAsset)
	r.GET("/media/captures/:command_id", h.redirectCapture)
}

func (h *Handler) redirectAsset(c *gin.Context) {
	assetID := c.Param("asset_id")
	asset, err := h.loadAsset(c.Request.Context(), assetID)
	if err != nil {
		c.String(http.StatusNotFound, "media asset not ready")
		return
	}
	if asset["upload_status"] != "uploaded" {
		c.String(http.StatusNotFound, "media asset not ready")
		return
	}
	target, err := h.downloadURL(c.Request.Context(), asset)
	if err != nil {
		c.String(http.StatusNotFound, "media asset not ready")
		return
	}
	c.Redirect(http.StatusFound, target)
}

func (h *Handler) redirectCapture(c *gin.Context) {
	commandID := c.Param("command_id")
	target, err := h.captureDownloadURL(c.Request.Context(), commandID)
	if err != nil {
		c.String(http.StatusNotFound, "capture image not ready")
		return
	}
	c.Redirect(http.StatusFound, target)
}
