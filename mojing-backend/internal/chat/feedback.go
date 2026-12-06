package chat

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/auth"
)

type feedbackURI struct {
	SessionID string `uri:"session_id" binding:"notblank"`
	MessageID string `uri:"message_id" binding:"notblank"`
}

type submitFeedbackRequest struct {
	Rating  string `json:"rating"`
	TraceID string `json:"trace_id"`
	Comment string `json:"comment"`
}

// submitMessageFeedback 接收小程序端对单条助手消息的赞/踩反馈，校验归属后转发至 mojing_agent /agent/feedback。
func (h *Handler) submitMessageFeedback(c *gin.Context) {
	var uri feedbackURI
	if err := c.ShouldBindUri(&uri); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"code": http.StatusBadRequest, "message": err.Error()})
		return
	}
	var req submitFeedbackRequest
	if err := c.ShouldBindJSON(&req); err != nil {
		c.JSON(http.StatusBadRequest, gin.H{"code": http.StatusBadRequest, "message": err.Error()})
		return
	}
	rating := strings.ToLower(strings.TrimSpace(req.Rating))
	if rating != "up" && rating != "down" {
		c.JSON(http.StatusBadRequest, gin.H{"code": http.StatusBadRequest, "message": "rating must be 'up' or 'down'"})
		return
	}

	userID := auth.Current(c).UserID
	traceID := strings.TrimSpace(req.TraceID)
	ctx := c.Request.Context()

	if h.db != nil {
		owned, err := h.checkSessionOwner(ctx, uri.SessionID, userID)
		if err != nil {
			c.JSON(http.StatusInternalServerError, gin.H{"code": http.StatusInternalServerError, "message": "check session ownership failed"})
			return
		}
		if !owned {
			c.JSON(http.StatusNotFound, gin.H{"code": http.StatusNotFound, "message": "session not found"})
			return
		}
	}

	if traceID == "" && h.db != nil {
		var dbTraceID string
		err := h.db.QueryRow(ctx, `
			select coalesce(trace_id, '')
			from backend.chat_messages
			where id = $1 and session_id = $2 and deleted = false
			limit 1
		`, uri.MessageID, uri.SessionID).Scan(&dbTraceID)
		if err != nil && !errors.Is(err, pgx.ErrNoRows) {
			c.JSON(http.StatusInternalServerError, gin.H{"code": http.StatusInternalServerError, "message": "lookup message trace_id failed"})
			return
		}
		traceID = strings.TrimSpace(dbTraceID)
	}
	if traceID == "" {
		c.JSON(http.StatusBadRequest, gin.H{"code": http.StatusBadRequest, "message": "trace_id is required"})
		return
	}

	if h.ingress == nil || !h.ingress.Configured() {
		c.JSON(http.StatusServiceUnavailable, gin.H{"code": http.StatusServiceUnavailable, "message": "agent feedback service unavailable"})
		return
	}

	if err := h.ingress.SubmitFeedback(ctx, agent.FeedbackRequest{
		TenantKey: userID,
		SessionID: uri.SessionID,
		MessageID: uri.MessageID,
		TraceID:   traceID,
		Rating:    rating,
		Comment:   strings.TrimSpace(req.Comment),
	}); err != nil {
		var statusErr *agent.UpstreamStatusError
		if errors.As(err, &statusErr) && statusErr.StatusCode >= 400 && statusErr.StatusCode < 600 {
			c.JSON(statusErr.StatusCode, gin.H{"code": statusErr.StatusCode, "message": statusErr.Error()})
			return
		}
		c.JSON(http.StatusBadGateway, gin.H{"code": http.StatusBadGateway, "message": err.Error()})
		return
	}

	c.JSON(http.StatusOK, gin.H{
		"code": 0,
		"data": gin.H{
			"ok":       true,
			"trace_id": traceID,
			"rating":   rating,
		},
	})
}

func (h *Handler) checkSessionOwner(ctx context.Context, sessionID, userID string) (bool, error) {
	var found string
	err := h.db.QueryRow(ctx, `
		select session_id
		from backend.chat_sessions
		where session_id = $1 and user_id = $2::uuid and deleted = false
		limit 1
	`, sessionID, userID).Scan(&found)
	if errors.Is(err, pgx.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, fmt.Errorf("query chat_sessions ownership: %w", err)
	}
	return found != "", nil
}
