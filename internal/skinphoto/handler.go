// Package skinphoto forwards /api/mojing/skin-photos/process to the skin photo
// processor service.
package skinphoto

import (
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/httpx"
	"mojing-backend/internal/upstream"
)

const defaultRegion = "额头"

type Handler struct {
	client *upstream.Client
}

func New(client *upstream.Client) *Handler {
	return &Handler{client: client}
}

func (h *Handler) Register(g *gin.RouterGroup) {
	g.POST("/skin-photos/process", h.process)
}

type processBody struct {
	ImageURL string `json:"imageUrl" binding:"required"`
	Region   string `json:"region"`
}

func (h *Handler) process(c *gin.Context) {
	var body processBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	if !h.client.Configured() {
		httpx.AppJSON(c, nil, httpx.Business("SKIN_PHOTO_BASE_URL_REQUIRED"))
		return
	}
	region := strings.TrimSpace(body.Region)
	if region == "" {
		region = defaultRegion
	}
	doc, err := h.client.Post(c.Request.Context(), upstream.Request{
		Path:     "/api/process",
		Body:     map[string]string{"image_url": strings.TrimSpace(body.ImageURL), "region": region},
		MapError: mapSkinPhotoError,
	})
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, modelFromDoc(doc, region), nil)
}

func mapSkinPhotoError(status int, _ []byte, transport error) error {
	if transport != nil {
		return httpx.Business("SKIN_PHOTO_REQUEST_FAILED")
	}
	if status == http.StatusUnprocessableEntity {
		return httpx.Business("SKIN_PHOTO_NO_FACE")
	}
	return nil
}

func modelFromDoc(doc gjson.Result, fallbackRegion string) gin.H {
	size := doc.Get("size")
	width, height := 0, 0
	if size.IsArray() {
		items := size.Array()
		if len(items) > 0 {
			width = int(items[0].Int())
		}
		if len(items) > 1 {
			height = int(items[1].Int())
		}
	}
	region := upstream.Text(doc, "region")
	if region == "" {
		region = fallbackRegion
	}
	out := gin.H{
		"imageUrl": upstream.Text(doc, "url", "image_url", "imageUrl"),
		"region":   region,
	}
	if n := int(size.Int()); n > 0 && !size.IsArray() {
		out["size"] = n
	} else if size.IsArray() && len(size.Array()) > 0 {
		out["size"] = int(size.Array()[0].Int())
	}
	if width > 0 {
		out["width"] = width
	}
	if height > 0 {
		out["height"] = height
	}
	return out
}
