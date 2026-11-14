package firmware

import (
	"context"
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

// RegisterPublic 将稳定固件下载重定向路由挂载到公开 HTTP 路由（无需用户 JWT）。
//
// 设计原因：魔镜硬件端（virtual-mirror / 实体固件）在执行 OTA 拉包时仅持有下发指令中的固定短链，
// 无法携带小程序用户态 Token；由服务端通过 302 重定向到短时效火山引擎 TOS 预签名 URL，
// 既保证对象存储私有桶安全，又避免把长而会过期的预签名 URL 直接固化进 MQTT 指令或数据库。
func (h *Handler) RegisterPublic(r gin.IRoutes) {
	r.GET("/api/mojing/firmware/releases/:release_id/download", h.downloadRelease)
}

// downloadRelease 处理硬件端或浏览器的固件包下载请求，生成 3600 秒有效的 TOS 预签名地址并返回 302 Found 重定向。
func (h *Handler) downloadRelease(c *gin.Context) {
	// 根据路径参数 release_id 查询数据库并向火山引擎 TOS 申请预签名下载 URL。
	target, err := h.FirmwareDownloadURL(c.Request.Context(), c.Param("release_id"))
	if err != nil {
		// 对外公开下载端点统一返回简洁 404 纯文本，避免暴露内部数据库或存储配置细节。
		c.String(http.StatusNotFound, "firmware release not found")
		return
	}
	// 使用 HTTP 302 Found 临时重定向，强制客户端每次拉取都请求最新预签名 URL 而非永久缓存（避免 301 缓存过期签名）。
	c.Redirect(http.StatusFound, target)
}

// FirmwareDownloadURL 校验固件版本已正式发布且对应介质已上传完成后，生成 TOS 预签名 GET 下载 URL。
//
// 参数：
//   - ctx: 请求上下文，用于数据库查询取消与超时控制；
//   - releaseID: 固件版本记录 UUID。
//
// 返回：有效期 3600 秒的 TOS 预签名下载链接；若记录不存在或未处于可下载状态返回 FIRMWARE_RELEASE_NOT_FOUND。
func (h *Handler) FirmwareDownloadURL(ctx context.Context, releaseID string) (string, error) {
	releaseID = strings.TrimSpace(releaseID)
	if releaseID == "" {
		return "", httpx.NotFound("FIRMWARE_RELEASE_NOT_FOUND")
	}
	var objectKey string
	// 联合校验：固件版本必须为 released 且未软删除；若关联了 media_assets 记录，则媒体上传状态必须为 uploaded。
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
	// 调用 TOS 客户端生成预签名 GET URL（不经过 Go 服务中转二进制流，节省服务端出口带宽）。
	return h.firmwarePresignGET(objectKey)
}
