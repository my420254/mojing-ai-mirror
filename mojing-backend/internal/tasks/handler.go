package tasks

import (
	"context"
	"errors"
	"log/slog"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"
	"mojing-backend/internal/agent"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
	"mojing-backend/internal/push"
)

// Service 封装了后台任务查询、结果读取、用户操作（重试/取消/关闭卡片）及旅程事件代理的 HTTP 处理逻辑。
type Service struct {
	// store 封装对 backend.backend_tasks 和 backend.chat_messages 的数据库操作。
	store store
	// agent 下游 mojing_agent HTTP 客户端，用于转发任务重试/取消指令及旅程事件。
	agent *agent.Client
	// push 实时消息发布器，用于在任务操作成功后通知用户其他终端/页面刷新；可为 nil。
	push push.Publisher
	// loc 业务展示时区（通常为 Asia/Shanghai），用于格式化返回给小程序的日期时间字符串。
	loc *time.Location
	// logger 结构化日志记录器。
	logger *slog.Logger
}

// New 构造任务服务实例。当实时推送开关关闭时，publisher 可传入 nil。
func New(db *pgxpool.Pool, agentClient *agent.Client, publisher push.Publisher, loc *time.Location, logger *slog.Logger) *Service {
	return &Service{store: store{db: db}, agent: agentClient, push: publisher, loc: loc, logger: logger}
}

// Register 将任务列表、详情、结果及操作路由挂载到受 auth.Require 鉴权保护的 /api/mojing 路由组。
func (s *Service) Register(g *gin.RouterGroup) {
	g.GET("/tasks", s.list)
	g.GET("/tasks/:task_id", s.detail)
	g.GET("/tasks/:task_id/result", s.result)
	g.POST("/tasks/:task_id/:action", s.action)
}

// RegisterJourney 将用户旅程事件上报路由 /api/agent/journey/event 挂载到受鉴权的 /api 路由组。
func (s *Service) RegisterJourney(g *gin.RouterGroup) {
	g.POST("/agent/journey/event", s.journeyEvent)
}

// RegisterAgent 将供 mojing_agent 回调的内部任务进度投影接口挂载到 /internal/agent 路由组。
func (s *Service) RegisterAgent(g *gin.RouterGroup) {
	g.POST("/tasks/:task_id/progress", s.projectProgress)
}

type progressProjectionBody struct {
	Status          string `json:"status"`
	Stage           string `json:"stage"`
	ProgressPercent int    `json:"progress_percent"`
	ContentID       string `json:"content_id"`
	ResultSummary   string `json:"result_summary"`
	FailureCode     string `json:"failure_code"`
	FailureMessage  string `json:"failure_message"`
}

func (s *Service) projectProgress(c *gin.Context) {
	taskID := strings.TrimSpace(c.Param("task_id"))
	if taskID == "" {
		httpx.AgentJSON(c, nil, httpx.InvalidParameter("task_id is required"))
		return
	}
	var body progressProjectionBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AgentJSON(c, nil, httpx.BindError(err))
		return
	}
	if body.ProgressPercent < 0 || body.ProgressPercent > 100 {
		httpx.AgentJSON(c, nil, httpx.InvalidParameter("progress_percent must be between 0 and 100"))
		return
	}
	if s.store.db == nil {
		httpx.AgentJSON(c, nil, httpx.Unavailable("POSTGRES_UNAVAILABLE"))
		return
	}
	userID, err := s.store.updateProgress(c.Request.Context(), taskID, body)
	if err != nil {
		if errors.Is(err, errNotFound) {
			httpx.AgentJSON(c, nil, httpx.NotFound("TASK_NOT_FOUND"))
			return
		}
		httpx.AgentJSON(c, nil, err)
		return
	}
	if userID != "" {
		s.publish(c.Request.Context(), userID, taskID)
	}
	httpx.AgentJSON(c, gin.H{"ok": true, "task_id": taskID}, nil)
}

// journeyEvent 接收小程序端上报的用户旅程埋点/状态事件，透传给 mojing_agent 记录。
func (s *Service) journeyEvent(c *gin.Context) {
	var body struct {
		Event string `json:"event" binding:"notblank"`
	}
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	out, err := s.agent.RecordJourneyEvent(c.Request.Context(), auth.Current(c).UserID, body.Event)
	httpx.AppJSON(c, out, agentError(err))
}

// listQuery 定义任务列表接口的查询参数绑定与校验规则。
type listQuery struct {
	TaskType string `form:"task_type"`
	Status   string `form:"status"`
	Limit    int    `form:"limit,default=20" binding:"min=1,max=100"`
	Offset   int    `form:"offset" binding:"min=0"`
}

// list 查询当前登录用户的分页任务列表，支持按 task_type 和 status 过滤。
func (s *Service) list(c *gin.Context) {
	var q listQuery
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	f := listFilter{UserID: auth.Current(c).UserID, TaskType: q.TaskType, Status: q.Status, Limit: q.Limit, Offset: q.Offset}
	records, total, err := s.store.list(c.Request.Context(), f)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	out := listModel{Tasks: make([]taskModel, 0, len(records)), Limit: f.Limit, Offset: f.Offset, Total: total}
	for _, r := range records {
		out.Tasks = append(out.Tasks, s.model(r))
	}
	httpx.AppJSON(c, out, nil)
}

// detail 查询当前登录用户的单条任务详情。
func (s *Service) detail(c *gin.Context) {
	r, err := s.find(c.Request.Context(), auth.Current(c).UserID, c.Param("task_id"))
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{"task": s.model(r)}, nil)
}

// result 读取已完成任务的结果载荷，并在首次读取时异步/尽力记录 result_read_at 时间戳。
// 状态守卫：
//   - failed / cancelled: 返回具体失败文案或 "TASK_FAILED" 业务错误；
//   - 非 completed（如 requested/accepted/progress）: 返回 "TASK_NOT_COMPLETED"；
//   - completed 但 content_id 尚为空: 返回 "TASK_RESULT_NOT_READY"。
func (s *Service) result(c *gin.Context) {
	user := auth.Current(c)
	ctx := c.Request.Context()
	r, err := s.find(ctx, user.UserID, c.Param("task_id"))
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	switch r.Status {
	case "completed":
	case "failed", "cancelled":
		httpx.AppJSON(c, nil, httpx.Business(firstText(r.FailureMessage, "TASK_FAILED")))
		return
	default:
		httpx.AppJSON(c, nil, httpx.Business("TASK_NOT_COMPLETED"))
		return
	}
	contentID := strings.TrimSpace(r.ContentID)
	if contentID == "" {
		httpx.AppJSON(c, nil, httpx.Business("TASK_RESULT_NOT_READY"))
		return
	}
	// 首次阅读打标失败只记 Warn 日志，不阻断用户查看已经就绪的任务结果。
	if err := s.store.markResultRead(ctx, user.UserID, r.TaskID); err != nil {
		s.logger.WarnContext(ctx, "task result_read_at update failed", "task_id", r.TaskID, "err", err)
	}
	httpx.AppJSON(c, gin.H{"result": resultModel{
		TaskID:       r.TaskID,
		ContentID:    contentID,
		RenderViewID: r.RenderViewID,
		DetailURL:    strings.TrimSpace(r.DetailURL),
		Title:        r.Title,
		Summary:      r.ResultSummary,
		TraceID:      r.TraceID,
		Card:         storedCard(r.CardJSON),
	}}, nil)
}

// find 按 (userID, taskID) 联合查询任务归属，空白 taskID 或未命中统一映射为 404 TASK_NOT_FOUND。
func (s *Service) find(ctx context.Context, userID, taskID string) (record, error) {
	taskID = strings.TrimSpace(taskID)
	if taskID == "" {
		return record{}, httpx.NotFound("TASK_NOT_FOUND")
	}
	r, err := s.store.find(ctx, userID, taskID)
	if errors.Is(err, errNotFound) {
		return record{}, httpx.NotFound("TASK_NOT_FOUND")
	}
	return r, err
}

// actionURI 绑定并限制路径中的动作只能为 retry / cancel / dismiss 之一。
type actionURI struct {
	TaskID string `uri:"task_id"`
	Action string `uri:"action" binding:"oneof=retry cancel dismiss"`
}

// actionBody 绑定用户操作携带的幂等键；
// 该幂等键将透传给 mojing_agent（上限 200 字节），使用 printascii 可确保 validator 校验的字符长度严格等于字节长度。
type actionBody struct {
	Key string `json:"idempotency_key" binding:"notblank,printascii,max=200"`
}

// action 处理用户对任务发起的 retry / cancel / dismiss 请求，并在成功后推送 task.changed 通知多端刷新。
func (s *Service) action(c *gin.Context) {
	var uri actionURI
	var body actionBody
	err := c.ShouldBindUri(&uri)
	if err == nil {
		err = c.ShouldBindJSON(&body)
	}
	if err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := auth.Current(c)
	ctx := c.Request.Context()
	r, err := s.find(ctx, user.UserID, uri.TaskID)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	out, err := s.act(ctx, user.UserID, r, uri.Action, body.Key)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	s.publish(ctx, user.UserID, out.TaskID)
	httpx.AppJSON(c, out, nil)
}

// act 执行任务操作的状态机前置检查与下游 Agent/DB 协调：
//   - dismiss: 仅本地关闭失败/已取消卡片，不调用 Agent；
//   - retry: 仅允许对 retryable=true 的 failed/cancelled 任务发起；
//   - cancel: 拒绝取消已经 completed 的任务；
//   - 调用顺序：由 Agent 掌握任务权威状态，必须先等待 s.agent.Act 同意并执行成功，再更新本地 PostgreSQL；
//     即使后续本地写库前客户端重放，Agent 也会按 idempotency_key 去重，从而安全可重试。
func (s *Service) act(ctx context.Context, userID string, r record, action, key string) (actionModel, error) {
	if action == "dismiss" {
		if !canDismiss(r.Status, r.CardJSON) {
			return actionModel{}, httpx.Business("TASK_NOT_DISMISSABLE")
		}
		return actionModel{TaskID: r.TaskID, Status: r.Status}, s.store.dismiss(ctx, userID, r.TaskID)
	}
	if action == "retry" && ((r.Status != "failed" && r.Status != "cancelled") || !r.Retryable) {
		return actionModel{}, httpx.Business("TASK_NOT_RETRYABLE")
	}
	if action == "cancel" && r.Status == "completed" {
		return actionModel{}, httpx.Business("TASK_ALREADY_COMPLETED")
	}
	// The Agent owns the task; the local row only follows once it agreed.
	// Writing after the call is safe to repeat: the Agent dedupes by key.
	outcome, err := s.agent.Act(ctx, action, userID, r.TaskID, key)
	if err != nil {
		return actionModel{}, agentError(err)
	}
	if action == "cancel" {
		err = s.store.cancel(ctx, userID, r.TaskID)
	} else {
		err = s.store.insertRetry(ctx, userID, r.TaskID, outcome.TaskID)
	}
	return actionModel{TaskID: outcome.TaskID, Status: outcome.Status}, err
}

// agentError 将底层 agent.Client 返回的哨兵错误映射为前端可识别的标准业务错误码。
func agentError(err error) error {
	var rejected *agent.RejectedError
	switch {
	case errors.Is(err, agent.ErrNotConfigured):
		return httpx.Business("TASK_ACTION_AUTH_UNCONFIGURED")
	case errors.Is(err, agent.ErrUnreachable):
		return httpx.Business("TASK_ACTION_UNAVAILABLE")
	case errors.As(err, &rejected):
		return httpx.Business("TASK_ACTION_REJECTED")
	case errors.Is(err, agent.ErrInvalidResponse):
		return httpx.Business("TASK_ACTION_INVALID_RESPONSE")
	}
	return err
}

// publish 向用户 tasks 实时频道广播 task.changed，通知小程序其他页面刷新。
// 采用 Best-Effort 策略：此时任务动作已在 Agent 和本地 DB 落盘，推送失败仅打 Warn 日志，不让用户请求报错。
func (s *Service) publish(ctx context.Context, userID, taskID string) {
	if s.push == nil {
		return
	}
	eventID := "evt_" + uuid.Must(uuid.NewV7()).String()
	traceID := firstText(platform.TraceID(ctx), "trace-"+eventID)
	msg := push.NewUserEvent(userID, "tasks", push.Event{
		EventID:    eventID,
		EventType:  "task.changed",
		SourceType: "task",
		SourceID:   taskID,
		TraceID:    traceID,
		OccurredAt: time.Now().UTC().Format(time.RFC3339Nano),
		Data:       map[string]any{"task_id": taskID},
	})
	if err := s.push.Publish(ctx, msg); err != nil {
		s.logger.WarnContext(ctx, "task.changed publish failed", "task_id", taskID, "err", err)
	}
}
