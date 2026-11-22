// Package skinphoto 提供 /api/mojing/skin-photos/process 接口，
// 将小程序或硬件端提交的面部局部照片 URL 代理转发至下游 Python 服务 skin_photo_processor
// 进行人脸检测、区域裁剪与标准化输出。
package skinphoto

import (
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/httpx"
	"mojing-backend/internal/upstream"
)

// defaultRegion 为未指定拍摄/分析面部区域时的默认区域值（“额头”）。
const defaultRegion = "额头"

// Handler 封装对 skin_photo_processor 上游服务的 HTTP 代理。
type Handler struct {
	client *upstream.Client
}

// New 构造面部照片处理 Handler。
func New(client *upstream.Client) *Handler {
	return &Handler{client: client}
}

// Register 将面部照片处理路由挂载到受鉴权保护的 /api/mojing 路由组。
func (h *Handler) Register(g *gin.RouterGroup) {
	g.POST("/skin-photos/process", h.process)
}

// processBody 定义客户端提交的 JSON 请求体。
// ImageURL 为必填待处理图片 URL；Region 为可选面部关注区域（如“额头”“脸颊”）。
type processBody struct {
	ImageURL string `json:"imageUrl" binding:"required"`
	Region   string `json:"region"`
}

// process 处理 POST /api/mojing/skin-photos/process 请求：
// 1. 校验请求体与上游配置状态；
// 2. 清洗 region（为空时兜底为“额头”）；
// 3. 调用上游 /api/process 并通过 mapSkinPhotoError 精准映射 422 无人脸错误；
// 4. 将返回结果归一化为小程序期望的 {imageUrl, region, size, width, height} 格式。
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

// mapSkinPhotoError 为 skin_photo_processor 定制上游错误映射：
//   - 传输失败统一返回 SKIN_PHOTO_REQUEST_FAILED（保留兼容错误码）；
//   - HTTP 422 Unprocessable Entity 表示图片中未检测到清晰人脸，映射为 SKIN_PHOTO_NO_FACE；
//   - 其余状态码返回 nil，交由 upstream.Client 按默认规则生成 SKIN_PHOTO_BAD_STATUS。
func mapSkinPhotoError(status int, _ []byte, transport error) error {
	if transport != nil {
		return httpx.Business("SKIN_PHOTO_REQUEST_FAILED")
	}
	if status == http.StatusUnprocessableEntity {
		return httpx.Business("SKIN_PHOTO_NO_FACE")
	}
	return nil
}

// modelFromDoc 将上游 /api/process 返回的 JSON 文档归一化为前端响应模型。
// 兼容下游 size 字段的两种历史形态：
//   - 数组形式 [width, height]：分别提取 width、height，并将 size 设为 width；
//   - 标量整数形式：直接写入 out["size"]。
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
	// 当 size 为标量正整数时直接赋值；若为非空数组则沿用首元素（宽度）作为 size 兼容值。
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
