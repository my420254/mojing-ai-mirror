// Package media 提供 /api/mojing/media/assets 系列媒体资产接口，
// 包括预签名直传创建、服务端代理直传（multipart）、资产元数据读取、上传完成确认以及对火山引擎 TOS 的重定向下载。
package media

import (
	"context"
	"log/slog"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/dbutil"
	"mojing-backend/internal/httpx"
)

const (
	// maxAppMediaUploadBytes 限制小程序通过服务端代理上传单张图片的最大体积为 5 MiB，防止大文件撑爆内存。
	maxAppMediaUploadBytes = 5 * 1024 * 1024
	// defaultUploadPresign 为 PUT 预签名直传 URL 默认有效期（秒）。
	defaultUploadPresign = 120
	// defaultDownloadPresign 为 GET 预签名下载 URL 默认有效期（秒）。
	defaultDownloadPresign = 300
)

// Handler 封装媒体资产路由处理器及惰性初始化的火山引擎 TOS 客户端。
type Handler struct {
	// db 为 PostgreSQL 连接池，用于持久化 backend.media_assets 记录与校验设备归属权。
	db *pgxpool.Pool
	// volc 保存火山引擎对象存储（TOS）Endpoint、Bucket、AK/SK 等配置。
	volc config.VolcTOS
	// stable 为稳定媒体访问基址（用于拼接对外暴露的稳定 /media/assets/:asset_id 链接）。
	stable string
	// tosOnce 保证并发场景下 TOS 客户端仅初始化一次。
	tosOnce sync.Once
	// tosCached 缓存已初始化的 tosStore 实例。
	tosCached *tosStore
	// tosErr 记录首次初始化 TOS 客户端时产生的配置或连接错误。
	tosErr error
}

// NewHandler 构造媒体 Handler；db 为数据库池，cfg 提供 VolcTOS 与稳定媒体域名配置。
func NewHandler(db *pgxpool.Pool, cfg config.Config) *Handler {
	return &Handler{db: db, volc: cfg.VolcTOS, stable: cfg.Runtime.StableMediaBaseURL}
}

// Register 将受保护的媒体管理路由挂载到已鉴权的 /api/mojing 路由组。
func (h *Handler) Register(g *gin.RouterGroup) {
	// POST /api/mojing/media/assets：创建资产记录并颁发客户端直传 TOS 的预签名 PUT URL。
	g.POST("/media/assets", h.create)
	// POST /api/mojing/media/assets/upload：服务端接收 multipart 图片并代传 TOS。
	g.POST("/media/assets/upload", h.upload)
	// GET /api/mojing/media/assets/:asset_id：查询私有媒体资产元数据（仅本人可读）。
	g.GET("/media/assets/:asset_id", h.get)
	// POST /api/mojing/media/assets/:asset_id/complete：客户端直传 TOS 完成后回调确认状态并获取临时下载链接。
	g.POST("/media/assets/:asset_id/complete", h.complete)
}

// createBody 定义客户端申请预签名上传资产的 JSON 入参结构。
type createBody struct {
	DeviceID   string `json:"device_id"`   // 可选：关联魔镜设备 UUID，非空时需校验当前用户是否已绑定该设备。
	SourceType string `json:"source_type"` // 来源类型（默认 "app_upload"，如拍照、聊天图等）。
	MediaType  string `json:"media_type"`  // 媒体类型（默认 "image"）。
	ObjectKey  string `json:"object_key"`  // 可选：自定义 TOS 对象键；留空时由后端按 userID + UUID 自动生成。
	MimeType   string `json:"mime_type"`   // 文件 MIME 类型（默认 "application/octet-stream"）。
	ByteSize   int64  `json:"byte_size"`   // 预期文件字节数。
	Quality    string `json:"quality"`     // 图像质量档位（如 low/medium/high）。
}

// assetURI 绑定路径参数中的 asset_id，并借助自定义 validator 拒绝空白字符串。
type assetURI struct {
	AssetID string `uri:"asset_id" binding:"notblank"`
}

// create 处理 POST /media/assets：校验绑定设备 -> 生成预签名 PUT URL -> 写入初始状态为 uploading 的资产行。
func (h *Handler) create(c *gin.Context) {
	var body createBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := auth.Current(c)
	ctx := c.Request.Context()
	// 若指定了设备 ID，先核验当前用户是否有效绑定该设备，防止跨租户伪造设备来源资产。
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
		// 统一按 uploads/<user_id>/<uuid> 规范分配对象键，避免路径遍历与覆盖冲突。
		objectKey = "uploads/" + user.UserID + "/" + uuid.Must(uuid.NewV7()).String()
	}
	mimeType := firstText(body.MimeType, "application/octet-stream")
	// 向 TOS 生成限时 120s 的 PUT 预签名地址，客户端随后可直接上传至对象存储而无需经过后端带宽。
	uploadURL, err := h.presignedURL(http.MethodPut, objectKey, mimeType)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	// 先以 upload_status='uploading' 落库占位，待客户端上传完成后调用 /complete 转正。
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

// upload 处理 POST /media/assets/upload：接收小程序 multipart 图片，校验格式与大小后直接流式上传 TOS 并更新为 uploaded。
func (h *Handler) upload(c *gin.Context) {
	user := auth.Current(c)
	ctx := c.Request.Context()
	// 提取表单字段 "file"。
	file, header, err := c.Request.FormFile("file")
	if err != nil {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("MEDIA_FILE_REQUIRED"))
		return
	}
	defer file.Close()
	// 嗅探文件头魔数并流式校验大小（不超过 maxAppMediaUploadBytes），避免读取恶意大文件到内存。
	prepared, err := prepareStreamingImageUpload(file, header.Size)
	if err != nil {
		httpx.AppJSON(c, nil, mapUploadPrepareErr(err))
		return
	}
	sourceType := firstText(c.PostForm("source_type"), "app_chat_upload")
	objectKey := "app-chat/" + user.UserID + "/" + uuid.Must(uuid.NewV7()).String() + prepared.extension
	client, err := h.tosClient()
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	// 先插库占据 asset_id（uploading 状态），保证对象与数据库记录具备可追溯映射。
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
	// 将合法图片流直接 Put 至 TOS（独立 30s 超时）；若上传失败则记录日志并软删除标记 failed。
	putCtx, putCancel := context.WithTimeout(ctx, 30*time.Second)
	defer putCancel()
	if err = client.Put(putCtx, objectKey, prepared.mimeType, prepared.contentLength, prepared.reader); err != nil {
		slog.WarnContext(ctx, "media tos upload failed", "asset_id", assetID, "err", err)
		if _, cleanErr := h.db.Exec(ctx, `
			update backend.media_assets
			set upload_status='failed', deleted=true, updated_at=now()
			where id=$1`, assetID); cleanErr != nil {
			slog.WarnContext(ctx, "media_assets cleanup update failed", "asset_id", assetID, "err", cleanErr)
		}
		httpx.AppJSON(c, nil, httpx.Internal("MEDIA_UPLOAD_FAILED"))
		return
	}
	// 使用 CAS 条件 where upload_status='uploading' 更新状态为 uploaded，防止并发重复提交或状态回退。
	tag, err := h.db.Exec(ctx, `
		update backend.media_assets
		set upload_status='uploaded', uploaded_at=now(), updated_at=now()
		where id=$1 and upload_status='uploading' and deleted=false`, assetID)
	if err != nil {
		// 数据库更新失败时回滚清理已上传的 TOS 孤儿对象。
		if delErr := client.Delete(ctx, objectKey); delErr != nil {
			slog.WarnContext(ctx, "media TOS rollback delete failed", "object_key", objectKey, "err", delErr)
		}
		httpx.AppJSON(c, nil, err)
		return
	}
	if tag.RowsAffected() == 0 {
		if delErr := client.Delete(ctx, objectKey); delErr != nil {
			slog.WarnContext(ctx, "media TOS rollback delete failed", "object_key", objectKey, "err", delErr)
		}
		httpx.AppJSON(c, nil, httpx.Internal("MEDIA_UPLOAD_FAILED"))
		return
	}
	// 同步更新内存返回 map 中的 upload_status，保证响应体与数据库一致。
	asset["upload_status"] = "uploaded"
	httpx.AppJSON(c, gin.H{"asset": asset, "stable_url": asset["media_url"]}, nil)
}

// get 处理 GET /media/assets/:asset_id：读取资产元数据并强制校验归属权（非本人返回 403 MEDIA_FORBIDDEN）。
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
	// 仅允许资产所有者查询私有元数据。
	if owner, _ := asset["user_id"].(string); owner != "" && owner != auth.Current(c).UserID {
		httpx.AppJSON(c, nil, httpx.NotAuthorized("MEDIA_FORBIDDEN"))
		return
	}
	httpx.AppJSON(c, asset, nil)
}

// complete 处理 POST /media/assets/:asset_id/complete：
// 客户端完成 TOS 预签名 PUT 后回调确认，更新数据库状态为 uploaded，并返回稳定链接与限时预签名下载链接。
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
	// 防止越权完成他人资产。
	if owner, _ := asset["user_id"].(string); owner != user.UserID {
		httpx.AppJSON(c, nil, httpx.NotAuthorized("MEDIA_FORBIDDEN"))
		return
	}
	// 使用 coalesce(uploaded_at, now()) 保证重复调用 /complete 幂等且不覆盖首次完成时间。
	if _, err = h.db.Exec(ctx, `
		update backend.media_assets
		set upload_status='uploaded', uploaded_at=coalesce(uploaded_at,now()), updated_at=now()
		where id=$1 and user_id=$2::uuid and deleted=false`, uri.AssetID, user.UserID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	// 关键同步：loadAsset 先前读出的内存 map 仍为 "uploading"，必须原地同步为 "uploaded"，
	// 否则紧接着调用 h.downloadURL(ctx, asset) 会误判资产未就绪并返回 404 MEDIA_NOT_READY。
	asset["upload_status"] = "uploaded"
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

// ensureDeviceBound 检查当前用户是否持有指定设备的 active 绑定关系。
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

// downloadURL 仅在资产已就绪（upload_status == "uploaded"）时签发限时 GET 预签名链接。
func (h *Handler) downloadURL(ctx context.Context, asset map[string]any) (string, error) {
	if asset["upload_status"] != "uploaded" {
		return "", httpx.NotFound("MEDIA_NOT_READY")
	}
	key, _ := asset["object_key"].(string)
	return h.presignedURL(http.MethodGet, key, "")
}

// mapUploadPrepareErr 将底层流式图片准备错误映射为业务可读的 400 参数错误码。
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

// Asset 供同进程其他包（如 chat 发送图片消息）按 assetID 加载媒体资产元数据。
func (h *Handler) Asset(ctx context.Context, assetID string) (map[string]any, error) {
	return h.loadAsset(ctx, assetID)
}

// DownloadURL 对外暴露已上传资产的短期签名 GET 下载链接。
func (h *Handler) DownloadURL(ctx context.Context, asset map[string]any) (string, error) {
	return h.downloadURL(ctx, asset)
}

var firstText = dbutil.FirstText
