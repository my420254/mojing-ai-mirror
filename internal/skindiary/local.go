package skindiary

import (
	"cmp"
	"context"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/httpx"
)

// WithStore attaches a local PostgreSQL pool. Once attached, diary reads use
// backend.skin_diaries only.
func (h *Handler) WithStore(pool *pgxpool.Pool) *Handler {
	h.pool = pool
	return h
}

func (h *Handler) localList(ctx context.Context, userID string, limit, offset int) (*history, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	var total int
	if err := h.pool.QueryRow(ctx, `
		SELECT count(*) FROM backend.skin_diaries
		WHERE user_id = $1::uuid AND deleted = false`, userID).Scan(&total); err != nil {
		return nil, false, err
	}
	if total == 0 {
		return &history{List: []*diary{}, Total: 0}, true, nil
	}
	rows, err := h.pool.Query(ctx, `
		SELECT diary_id, payload_json::text
		FROM backend.skin_diaries
		WHERE user_id = $1::uuid AND deleted = false
		ORDER BY created_at DESC
		LIMIT $2 OFFSET $3`, userID, limit, offset)
	if err != nil {
		return nil, false, err
	}
	defer rows.Close()

	list := make([]*diary, 0, limit)
	for rows.Next() {
		var diaryID, payloadText string
		if err := rows.Scan(&diaryID, &payloadText); err != nil {
			return nil, false, err
		}
		if d := fromRecord(gjson.Parse(payloadText)); d != nil {
			d.ID = cmp.Or(d.ID, diaryID)
			d.ContentID = cmp.Or(d.ContentID, diaryID)
			list = append(list, h.withStableImages(ctx, userID, d))
		}
	}
	return &history{List: list, Total: total}, true, rows.Err()
}

func (h *Handler) localDetail(ctx context.Context, userID, diaryID string) (*diary, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	var payloadText string
	err := h.pool.QueryRow(ctx, `
		SELECT payload_json::text
		FROM backend.skin_diaries
		WHERE user_id = $1::uuid AND deleted = false AND (diary_id = $2 OR task_id = $2)
		ORDER BY created_at DESC LIMIT 1`, userID, diaryID).Scan(&payloadText)
	if err == pgx.ErrNoRows {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	d := fromRecord(gjson.Parse(payloadText))
	if d == nil {
		return nil, false, httpx.NotFound(contentNotFound)
	}
	return h.withStableImages(ctx, userID, d), true, nil
}

func (h *Handler) localByRequest(ctx context.Context, userID string, q byRequestQuery) (*diary, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	var payloadText string
	err := h.pool.QueryRow(ctx, `
		SELECT payload_json::text
		FROM backend.skin_diaries
		WHERE user_id = $1::uuid AND deleted = false
		  AND (task_id = $2 OR (session_id = $3 AND message_id = $4))
		ORDER BY created_at DESC LIMIT 1`, userID, q.TaskID, q.SessionID, q.MessageID).Scan(&payloadText)
	if err == pgx.ErrNoRows {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	d := fromRecord(gjson.Parse(payloadText))
	if d == nil {
		return nil, false, httpx.NotFound(contentNotFound)
	}
	return h.withStableImages(ctx, userID, d), true, nil
}
