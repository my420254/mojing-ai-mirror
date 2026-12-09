// Package skinanalysis serves read-only /api/mojing/skin-analyses queries from backend.skin_analyses.
package skinanalysis

import (
	"context"
	"errors"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
)

const (
	notFound        = "SKIN_ANALYSIS_NOT_FOUND"
	contentNotFound = "SKIN_ANALYSIS_CONTENT_NOT_FOUND"
)

type Handler struct {
	pool *pgxpool.Pool
}

func New(pool *pgxpool.Pool) *Handler {
	return &Handler{pool: pool}
}

func (h *Handler) WithStore(pool *pgxpool.Pool) *Handler {
	h.pool = pool
	return h
}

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
		return h.cardByRequest(ctx, userID, q)
	})
}

func (h *Handler) byTask(c *gin.Context) {
	var uri byTaskURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (*cardModel, error) {
		return h.cardByTask(ctx, userID, uri.TaskID)
	})
}

func (h *Handler) detail(c *gin.Context) {
	var uri detailURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (*cardModel, error) {
		return h.cardByID(ctx, userID, uri.ID)
	})
}

func (h *Handler) cardByRequest(ctx context.Context, userID string, q byRequestQuery) (*cardModel, error) {
	return h.fetchCard(ctx, `
		SELECT payload_json::text
		FROM backend.skin_analyses
		WHERE user_id = $1::uuid AND deleted = false
		  AND (task_id = $2 OR (session_id = $3 AND message_id = $4))
		ORDER BY created_at DESC LIMIT 1`,
		userID, q.TaskID, q.SessionID, q.MessageID)
}

func (h *Handler) cardByTask(ctx context.Context, userID, taskID string) (*cardModel, error) {
	return h.fetchCard(ctx, `
		SELECT payload_json::text
		FROM backend.skin_analyses
		WHERE user_id = $1::uuid AND deleted = false AND task_id = $2
		ORDER BY created_at DESC LIMIT 1`,
		userID, taskID)
}

func (h *Handler) cardByID(ctx context.Context, userID, analysisID string) (*cardModel, error) {
	return h.fetchCard(ctx, `
		SELECT payload_json::text
		FROM backend.skin_analyses
		WHERE user_id = $1::uuid AND deleted = false AND (analysis_id = $2 OR task_id = $2)
		ORDER BY created_at DESC LIMIT 1`,
		userID, analysisID)
}

func (h *Handler) serve(c *gin.Context, fetch func(context.Context, string) (*cardModel, error)) {
	if h.pool == nil {
		httpx.AppJSON(c, nil, httpx.Unavailable("SKIN_ANALYSIS_STORE_UNAVAILABLE"))
		return
	}
	card, err := fetch(c.Request.Context(), auth.Current(c).UserID)
	httpx.AppJSON(c, card, err)
}

func (h *Handler) fetchCard(ctx context.Context, sql string, args ...any) (*cardModel, error) {
	var payloadText string
	err := h.pool.QueryRow(ctx, sql, args...).Scan(&payloadText)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound(notFound)
	}
	if err != nil {
		return nil, err
	}
	card := cardFromRecord(gjson.Parse(payloadText))
	if card == nil {
		return nil, httpx.NotFound(contentNotFound)
	}
	return card, nil
}
