// Package chat 实现小程序端（/api/mojing/chat/*、/api/mojing/messages/sync）与 Agent 内部投影回调的对话核心服务。
// 在三端架构（小程序 <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中：
// 1. 维护 App 对话会话（chat_sessions）与消息（chat_messages）的 CRUD、游标同步及幂等写入；
// 2. 作为 SSE 流式代理，将用户消息与决策卡片确认转发至 mojing_agent /agent/ingress，并在流结束时落库与触发 Centrifuge 实时推送；
// 3. 接收 mojing_agent 与硬件设备的投影回调（agentChatMessages、agentHardwareDialogues、DeviceHardwareDialogue）；
// 4. 基于 PostgreSQL 窗口函数（hardwareSegmentsCTE）聚合硬件对话时间分段（2 小时静默切段）与消息列表。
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
// 聚合对话模块所需的全部下游依赖。
type Handler struct {
	// db 为 PostgreSQL 连接池，用于会话/消息事务读写及硬件历史只读查询。
	db *pgxpool.Pool
	// devices 用于校验设备绑定归属（EnsureBound）及硬件身份解析/鉴权。
	devices *device.Handler
	// media 用于解析媒体资产元数据与生成 Agent 可访问的临时签名下载 URL。
	media *media.Handler
	// ingress 为 mojing_agent 对话入口与上下文边界重置客户端；可为未配置状态（降级本地流）。
	ingress *agent.IngressClient
	// push 为 Centrifuge 实时消息推送发布器，用于下发 messages.changed 通知。
	push push.Publisher
	// stable 将签名或易失媒体 URL 重写为稳定可访问链接，防止历史消息图片过期。
	stable *media.Stable
	// logger 结构化日志器，记录流式降级及异步推送告警。
	logger *slog.Logger
}

// New wires chat handlers. ingress may be unconfigured; session CRUD and
// history still work, and send falls back to a best-effort local stream.
// 构造对话处理器；若传入 nil logger，则自动回退到 slog.Default()。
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
// 挂载小程序端需 Bearer JWT 鉴权的全部对话路由。
func (h *Handler) Register(g *gin.RouterGroup) {
	g.POST("/chat/sessions", h.createSession)
	g.GET("/chat/sessions", h.listSessions)
	g.DELETE("/chat/sessions/:session_id", h.deleteSession)
	g.POST("/chat/sessions/:session_id/boundary", h.recordBoundary)
	g.POST("/chat/sessions/:session_id/send", h.sendMessage)
	g.POST("/chat/sessions/:session_id/messages/:message_id/feedback", h.submitMessageFeedback)
	g.GET("/chat/sessions/:session_id/messages", h.listMessages)
	g.POST("/messages/sync", h.syncMessages)
	g.GET("/chat/hardware-segments", h.listHardwareSegments)
	g.GET("/chat/sessions/:session_id/hardware-segments/:segment_id/messages", h.hardwareSegmentMessages)
}

// sessionURI 绑定路径参数中的 session_id（非空校验）。
type sessionURI struct {
	SessionID string `uri:"session_id" binding:"notblank"`
}

// segmentURI 绑定硬件分段消息接口路径中的 session_id 与 segment_id（均为非空）。
type segmentURI struct {
	SessionID string `uri:"session_id" binding:"notblank"`
	SegmentID string `uri:"segment_id" binding:"notblank"`
}

const (
	// decisionReplayWindow 定义决策卡片确认的防重放窗口（30 秒内重复提交同一选项直接回放原卡片结果）。
	decisionReplayWindow = 30 * time.Second
	// streamTimeout 定义单次 SSE 对话发送的最长执行时间（10 分钟），脱离全局 10 秒请求超时。
	streamTimeout = 10 * time.Minute
)
