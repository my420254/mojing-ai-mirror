package skinanalysis

import (
	"context"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"
)

// WithStore attaches a local PostgreSQL pool. Once attached, analysis reads use
// backend.skin_analyses only.
func (h *Handler) WithStore(pool *pgxpool.Pool) *Handler {
	h.pool = pool
	return h
}

func (h *Handler) localByRequest(ctx context.Context, userID string, q byRequestQuery) (*cardModel, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	var payloadText string
	err := h.pool.QueryRow(ctx, `
		SELECT payload_json::text
		FROM backend.skin_analyses
		WHERE user_id = $1::uuid AND deleted = false
		  AND (task_id = $2 OR (session_id = $3 AND message_id = $4))
		ORDER BY created_at DESC LIMIT 1`, userID, q.TaskID, q.SessionID, q.MessageID).Scan(&payloadText)
	if err == pgx.ErrNoRows {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	return cardFromRecord(gjson.Parse(payloadText)), true, nil
}

func (h *Handler) localByTask(ctx context.Context, userID, taskID string) (*cardModel, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	var payloadText string
	err := h.pool.QueryRow(ctx, `
		SELECT payload_json::text
		FROM backend.skin_analyses
		WHERE user_id = $1::uuid AND deleted = false AND task_id = $2
		ORDER BY created_at DESC LIMIT 1`, userID, taskID).Scan(&payloadText)
	if err == pgx.ErrNoRows {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	return cardFromRecord(gjson.Parse(payloadText)), true, nil
}

func (h *Handler) localDetail(ctx context.Context, userID, analysisID string) (*cardModel, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	var payloadText string
	err := h.pool.QueryRow(ctx, `
		SELECT payload_json::text
		FROM backend.skin_analyses
		WHERE user_id = $1::uuid AND deleted = false AND (analysis_id = $2 OR task_id = $2)
		ORDER BY created_at DESC LIMIT 1`, userID, analysisID).Scan(&payloadText)
	if err == pgx.ErrNoRows {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	return cardFromRecord(gjson.Parse(payloadText)), true, nil
}
