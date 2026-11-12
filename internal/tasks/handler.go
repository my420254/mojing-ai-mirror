package tasks

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"
	"mojing-backend/internal/agent"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
	"mojing-backend/internal/push"
)

const maxKeyLength = 200

type Service struct {
	store  store
	auth   *auth.Authenticator
	agent  *agent.Client
	push   push.Publisher
	loc    *time.Location
	logger *slog.Logger
}

// New wires the task API. publisher may be nil when realtime push is off.
func New(db *pgxpool.Pool, authn *auth.Authenticator, agentClient *agent.Client, publisher push.Publisher, loc *time.Location, logger *slog.Logger) *Service {
	return &Service{store: store{db: db}, auth: authn, agent: agentClient, push: publisher, loc: loc, logger: logger}
}

// Register mounts the routes on the /api/mojing group.
func (s *Service) Register(g *gin.RouterGroup) {
	g.GET("/tasks", s.list)
	g.GET("/tasks/:task_id", s.detail)
	g.GET("/tasks/:task_id/result", s.result)
	g.POST("/tasks/:task_id/:action", s.action)
}

func (s *Service) user(c *gin.Context) (auth.User, error) {
	return s.auth.Authenticate(c.Request.Context(), c.GetHeader("Authorization"))
}

func (s *Service) list(c *gin.Context) {
	user, err := s.user(c)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	f := listFilter{
		UserID:   user.UserID,
		TaskType: c.Query("task_type"),
		Status:   c.Query("status"),
		Limit:    queryInt(c, "limit"),
		Offset:   max(queryInt(c, "offset"), 0),
	}
	if f.Limit <= 0 {
		f.Limit = 20
	}
	f.Limit = min(f.Limit, 100)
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

func (s *Service) detail(c *gin.Context) {
	user, err := s.user(c)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	r, err := s.find(c.Request.Context(), user.UserID, c.Param("task_id"))
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{"task": s.model(r)}, nil)
}

func (s *Service) result(c *gin.Context) {
	user, err := s.user(c)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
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

// action validates before authenticating, in field order, with GoFrame's
// messages: the mini program shows these texts as they are.
func (s *Service) action(c *gin.Context) {
	action := c.Param("action")
	if action != "retry" && action != "cancel" && action != "dismiss" {
		httpx.AppJSON(c, nil, httpx.Validation("The action value `"+action+"` is not in acceptable range: retry,cancel,dismiss"))
		return
	}
	key := idempotencyKey(c)
	if key == "" {
		httpx.AppJSON(c, nil, httpx.Validation("The idempotency_key field is required"))
		return
	}
	if utf8.RuneCountInString(key) > maxKeyLength {
		httpx.AppJSON(c, nil, httpx.Validation("The idempotency_key value `"+key+"` length must be equal or lesser than 200"))
		return
	}
	user, err := s.user(c)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if strings.TrimSpace(key) == "" || len(key) > maxKeyLength {
		httpx.AppJSON(c, nil, httpx.Business("TASK_ACTION_INVALID"))
		return
	}
	ctx := c.Request.Context()
	taskID := strings.TrimSpace(c.Param("task_id"))
	r, err := s.find(ctx, user.UserID, taskID)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	out, err := s.act(ctx, user.UserID, r, action, key)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	s.publish(ctx, user.UserID, out.TaskID)
	httpx.AppJSON(c, out, nil)
}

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

// publish tells the user's other screens to refresh. It is best effort: the
// action already succeeded and the list is the source of truth.
func (s *Service) publish(ctx context.Context, userID, taskID string) {
	if s.push == nil {
		return
	}
	eventID := "evt_" + uuid.NewString()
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

// idempotencyKey reads the JSON body first, then the query string, as
// GoFrame's request parsing did.
func idempotencyKey(c *gin.Context) string {
	var body struct {
		Key string `json:"idempotency_key"`
	}
	if raw, err := io.ReadAll(io.LimitReader(c.Request.Body, 16<<10)); err == nil && len(raw) > 0 {
		_ = json.Unmarshal(raw, &body)
	}
	if body.Key != "" {
		return body.Key
	}
	return c.Query("idempotency_key")
}

func queryInt(c *gin.Context, name string) int {
	n, err := strconv.Atoi(strings.TrimSpace(c.Query(name)))
	if err != nil {
		return 0
	}
	return n
}
