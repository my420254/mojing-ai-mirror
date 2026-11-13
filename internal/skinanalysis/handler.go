// Package skinanalysis serves /api/mojing/skin-analyses: the skin processor's
// analysis results, read for the current user and shaped as the chat card.
package skinanalysis

import (
	"context"
	"net/url"

	"github.com/gin-gonic/gin"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/upstream"
)

const (
	notFound        = "SKIN_ANALYSIS_NOT_FOUND"
	contentNotFound = "SKIN_ANALYSIS_CONTENT_NOT_FOUND"
)

type Handler struct {
	processor *upstream.Client
}

func New(processor *upstream.Client) *Handler {
	return &Handler{processor: processor}
}

// Register mounts the routes on a /api/mojing group guarded by auth.Require.
func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/skin-analyses/by-request", h.byRequest)
	g.GET("/skin-analyses/by-task/:task_id", h.byTask)
	g.GET("/skin-analyses/:analysis_id", h.detail)
}

type byRequestQuery struct {
	TaskID    string `form:"task_id" binding:"notblank"`
	SessionID string `form:"session_id" binding:"notblank"`
	MessageID string `form:"message_id" binding:"notblank"`
}

type byTaskURI struct {
	TaskID string `uri:"task_id" binding:"notblank"`
}

type detailURI struct {
	ID string `uri:"analysis_id" binding:"notblank"`
}

func (h *Handler) byRequest(c *gin.Context) {
	var q byRequestQuery
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (*cardModel, error) {
		doc, err := h.processor.Get(ctx, upstream.Request{
			Path:     "/skin-analysis/service-contents",
			Query:    url.Values{"task_id": {q.TaskID}, "user_id": {userID}, "session_id": {q.SessionID}, "message_id": {q.MessageID}},
			NotFound: notFound,
		})
		return firstCardOf(doc, err)
	})
}

func (h *Handler) byTask(c *gin.Context) {
	var uri byTaskURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (*cardModel, error) {
		doc, err := h.processor.Get(ctx, upstream.Request{
			Path:       "/skin-analysis/service-contents/by-task/{task_id}",
			PathParams: map[string]string{"task_id": uri.TaskID},
			Query:      url.Values{"user_id": {userID}},
			NotFound:   notFound,
		})
		return firstCardOf(doc, err)
	})
}

func (h *Handler) detail(c *gin.Context) {
	var uri detailURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (*cardModel, error) {
		doc, err := h.processor.Get(ctx, upstream.Request{
			Path:       "/skin-analysis/service-contents/{id}",
			PathParams: map[string]string{"id": uri.ID},
			Query:      url.Values{"user_id": {userID}},
			NotFound:   notFound,
		})
		if err != nil {
			return nil, err
		}
		if card := cardFromRecord(upstream.Object(doc, "service_content")); card != nil {
			return card, nil
		}
		return cardFromRecord(doc), nil
	})
}

func firstCardOf(doc gjson.Result, err error) (*cardModel, error) {
	if err != nil {
		return nil, err
	}
	return firstCard(doc), nil
}

// serve answers contentNotFound when the processor has no matching content.
func (h *Handler) serve(c *gin.Context, fetch func(context.Context, string) (*cardModel, error)) {
	if !h.processor.Configured() {
		httpx.AppJSON(c, nil, h.processor.NotConfigured())
		return
	}
	card, err := fetch(c.Request.Context(), auth.Current(c).UserID)
	if err == nil && card == nil {
		err = httpx.NotFound(contentNotFound)
	}
	httpx.AppJSON(c, card, err)
}
