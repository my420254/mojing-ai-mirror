// Package skinanalysis serves /api/mojing/skin-analyses: the skin processor's
// analysis results, read for the current user and shaped as the chat card.
package skinanalysis

import (
	"context"
	"net/url"
	"strings"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/jsonx"
	"mojing-backend/internal/upstream"
)

const (
	notFound        = "SKIN_ANALYSIS_NOT_FOUND"
	contentNotFound = "SKIN_ANALYSIS_CONTENT_NOT_FOUND"
)

type Handler struct {
	auth      *auth.Authenticator
	processor *upstream.Client
}

func New(authn *auth.Authenticator, processor *upstream.Client) *Handler {
	return &Handler{auth: authn, processor: processor}
}

// Register mounts the routes on the /api/mojing group.
func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/skin-analyses/by-request", h.byRequest)
	g.GET("/skin-analyses/by-task/:task_id", h.byTask)
	g.GET("/skin-analyses/:analysis_id", h.detail)
}

type byRequestQuery struct {
	TaskID    string `form:"task_id" binding:"required"`
	SessionID string `form:"session_id" binding:"required"`
	MessageID string `form:"message_id" binding:"required"`
}

// byRequest validates the query before authenticating, as GoFrame did.
func (h *Handler) byRequest(c *gin.Context) {
	var req byRequestQuery
	if err := httpx.Bind(c, &req); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	q := url.Values{
		"task_id":    {strings.TrimSpace(req.TaskID)},
		"session_id": {strings.TrimSpace(req.SessionID)},
		"message_id": {strings.TrimSpace(req.MessageID)},
	}
	h.serve(c, nil, func(ctx context.Context, userID string) (*content, error) {
		q.Set("user_id", userID)
		raw, err := h.processor.GetJSON(ctx, "/skin-analysis/service-contents", q, notFound)
		if err != nil {
			return nil, err
		}
		return firstContent(raw), nil
	})
}

func (h *Handler) detail(c *gin.Context) {
	id := strings.TrimSpace(c.Param("analysis_id"))
	h.serve(c, required(id, "SKIN_ANALYSIS_ID_REQUIRED"), func(ctx context.Context, userID string) (*content, error) {
		raw, err := h.processor.GetJSON(ctx, "/skin-analysis/service-contents/"+url.PathEscape(id), url.Values{"user_id": {userID}}, notFound)
		if err != nil {
			return nil, err
		}
		if found := contentFromRecord(jsonx.Map(raw, "service_content")); found != nil {
			return found, nil
		}
		return contentFromRecord(raw), nil
	})
}

func (h *Handler) byTask(c *gin.Context) {
	taskID := strings.TrimSpace(c.Param("task_id"))
	h.serve(c, required(taskID, "SKIN_ANALYSIS_TASK_ID_REQUIRED"), func(ctx context.Context, userID string) (*content, error) {
		raw, err := h.processor.GetJSON(ctx, "/skin-analysis/service-contents/by-task/"+url.PathEscape(taskID), url.Values{"user_id": {userID}}, notFound)
		if err != nil {
			return nil, err
		}
		return firstContent(raw), nil
	})
}

// serve checks in HotGo's order: token, argument (a path value that is blank
// once trimmed), processor configuration, then the processor's answer.
func (h *Handler) serve(c *gin.Context, argErr error, fetch func(context.Context, string) (*content, error)) {
	user, err := h.auth.Authenticate(c.Request.Context(), c.GetHeader("Authorization"))
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if argErr != nil {
		httpx.AppJSON(c, nil, argErr)
		return
	}
	if !h.processor.Configured() {
		httpx.AppJSON(c, nil, h.processor.NotConfigured())
		return
	}
	found, err := fetch(c.Request.Context(), strings.TrimSpace(user.UserID))
	if err == nil && found == nil {
		err = httpx.NotFound(contentNotFound)
	}
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, card(found), nil)
}

func required(value, code string) error {
	if value == "" {
		return httpx.InvalidParameter(code)
	}
	return nil
}
