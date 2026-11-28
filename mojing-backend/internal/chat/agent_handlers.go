// 本文件（agent_handlers.go）挂载 mojing_agent 调用 mojing-backend 的内部投影 HTTP 路由（使用 HotGo mojingJSON 响应信封）：
//   - POST /chat-messages: Agent 主动推送助手消息/业务事件卡片投影；
//   - POST /media-download-url: 为 Agent 单点刷新过期的媒体签名下载链接。
package chat

import (
	"errors"
	"io"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/httpx"
	"mojing-backend/internal/media"
	"mojing-backend/internal/platform"
)

// RegisterAgent mounts agent projection routes (HotGo mojingJSON envelope).
// 将内部投影端点注册到受内部 Token 保护的路由组上。
func (h *Handler) RegisterAgent(g *gin.RouterGroup) {
	g.POST("/chat-messages", h.agentChatMessages)
	g.POST("/media-download-url", h.agentMediaDownloadURL)
}

// agentChatMessages 处理 POST /chat-messages，允许空请求体（io.EOF 透传至业务校验）并投影 Agent 消息与卡片。
func (h *Handler) agentChatMessages(c *gin.Context) {
	var req agentMessageReq
	// 忽略空 Body 导致的 io.EOF，使后续逻辑统一返回精确的字段级业务错误码。
	if err := c.ShouldBindJSON(&req); err != nil && !errors.Is(err, io.EOF) {
		httpx.JSON(c, nil, httpx.BindError(err))
		return
	}
	data, err := h.projectAgentMessage(c.Request.Context(), req, platform.TraceID(c.Request.Context()))
	httpx.JSON(c, data, err)
}

// agentMediaDownloadURL 处理 POST /media-download-url，支持按 url、urls、asset_id、object_key 单点刷新媒体预签名下载链接。
func (h *Handler) agentMediaDownloadURL(c *gin.Context) {
	var req media.RefreshRequest
	if err := c.ShouldBindJSON(&req); err != nil && !errors.Is(err, io.EOF) {
		httpx.JSON(c, nil, httpx.BindError(err))
		return
	}
	res, err := h.media.RefreshMedia(c.Request.Context(), req)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	out := gin.H{"download_url": res.DownloadURL}
	if len(res.DownloadURLs) > 0 {
		out["download_urls"] = res.DownloadURLs
	}
	httpx.JSON(c, out, nil)
}
