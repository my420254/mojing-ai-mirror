package chat

import (
	"errors"
	"io"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

// RegisterAgent mounts agent projection routes (HotGo mojingJSON envelope).
func (h *Handler) RegisterAgent(g *gin.RouterGroup) {
	g.POST("/chat-messages", h.agentChatMessages)
	g.POST("/media-download-url", h.agentMediaDownloadURL)
	g.POST("/hardware-dialogues", h.agentHardwareDialogues)
}

type mediaDownloadReq struct {
	URL string `json:"url"`
}

func (h *Handler) agentChatMessages(c *gin.Context) {
	var req agentMessageReq
	if err := c.ShouldBindJSON(&req); err != nil && !errors.Is(err, io.EOF) {
		httpx.JSON(c, nil, httpx.BindError(err))
		return
	}
	data, err := h.projectAgentMessage(c.Request.Context(), req, platform.TraceID(c.Request.Context()))
	httpx.JSON(c, data, err)
}

func (h *Handler) agentMediaDownloadURL(c *gin.Context) {
	var req mediaDownloadReq
	if err := c.ShouldBindJSON(&req); err != nil && !errors.Is(err, io.EOF) {
		httpx.JSON(c, nil, httpx.BindError(err))
		return
	}
	downloadURL, err := h.media.RefreshDownloadURL(c.Request.Context(), req.URL)
	if err != nil {
		httpx.JSON(c, nil, err)
		return
	}
	httpx.JSON(c, gin.H{"download_url": downloadURL}, nil)
}

func (h *Handler) agentHardwareDialogues(c *gin.Context) {
	var req hardwareDialogueReq
	if err := c.ShouldBindJSON(&req); err != nil && !errors.Is(err, io.EOF) {
		httpx.JSON(c, nil, httpx.BindError(err))
		return
	}
	data, err := h.projectHardwareDialogue(c.Request.Context(), req, platform.TraceID(c.Request.Context()))
	httpx.JSON(c, data, err)
}
