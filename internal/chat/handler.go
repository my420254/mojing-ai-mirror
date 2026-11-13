package chat

import (
	"log/slog"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/device"
	"mojing-backend/internal/media"
	"mojing-backend/internal/push"
)

// Handler serves the mini-program chat APIs under /api/mojing.
type Handler struct {
	db      *pgxpool.Pool
	devices *device.Handler
	media   *media.Handler
	ingress *agent.IngressClient
	push    push.Publisher
	stable  *media.Stable
	logger  *slog.Logger
}

// New wires chat handlers. ingress may be unconfigured; session CRUD and
// history still work, and send falls back to a best-effort local stream.
func New(
	db *pgxpool.Pool,
	devices *device.Handler,
	mediaHandler *media.Handler,
	ingress *agent.IngressClient,
	publisher push.Publisher,
	logger *slog.Logger,
) *Handler {
	if logger == nil {
		logger = slog.Default()
	}
	return &Handler{
		db:      db,
		devices: devices,
		media:   mediaHandler,
		ingress: ingress,
		push:    publisher,
		stable:  media.NewStable(db),
		logger:  logger,
	}
}

// Register mounts Bearer-auth chat routes on /api/mojing.
func (h *Handler) Register(g *gin.RouterGroup) {
	g.POST("/chat/sessions", h.createSession)
	g.GET("/chat/sessions", h.listSessions)
	g.DELETE("/chat/sessions/:session_id", h.deleteSession)
	g.POST("/chat/sessions/:session_id/boundary", h.recordBoundary)
	g.POST("/chat/sessions/:session_id/send", h.sendMessage)
	g.GET("/chat/sessions/:session_id/messages", h.listMessages)
	g.POST("/messages/sync", h.syncMessages)
	g.GET("/chat/hardware-segments", h.listHardwareSegments)
	g.GET("/chat/sessions/:session_id/hardware-segments/:segment_id/messages", h.hardwareSegmentMessages)
}

type sessionURI struct {
	SessionID string `uri:"session_id" binding:"notblank"`
}

type segmentURI struct {
	SessionID string `uri:"session_id" binding:"notblank"`
	SegmentID string `uri:"segment_id" binding:"notblank"`
}

const (
	decisionReplayWindow = 30 * time.Second
	streamTimeout        = 10 * time.Minute
)
