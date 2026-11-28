package skindiary

import (
	"cmp"
	"context"
	"strings"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/httpx"
)

func resolveLocalDiaryAnalyzedAt(rawAnalyzedAt, dbCreatedAtShanghai string) string {
	raw := strings.TrimSpace(rawAnalyzedAt)
	created := strings.TrimSpace(dbCreatedAtShanghai)
	if raw == "" {
		return created
	}
	// 历史或本地落盘的 payload_json 若只写了 YYYY-MM-DD（或 00:00:00），用真实入库北京时间补齐时分秒，避免前端显示 00:00
	if created != "" && (len(raw) == 10 || strings.HasSuffix(raw, "00:00:00")) {
		return created
	}
	return raw
}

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
		SELECT diary_id, payload_json::text, to_char(created_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI:SS')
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
		var diaryID, payloadText, createdAtShanghai string
		if err := rows.Scan(&diaryID, &payloadText, &createdAtShanghai); err != nil {
			return nil, false, err
		}
		if d := fromRecord(gjson.Parse(payloadText)); d != nil {
			d.ID = cmp.Or(d.ID, diaryID)
			d.ContentID = cmp.Or(d.ContentID, diaryID)
			d.AnalyzedAt = resolveLocalDiaryAnalyzedAt(d.AnalyzedAt, createdAtShanghai)
			list = append(list, h.withStableImages(ctx, userID, d))
		}
	}
	return &history{List: list, Total: total}, true, rows.Err()
}

func (h *Handler) localDetail(ctx context.Context, userID, diaryID string) (*diary, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	var payloadText, createdAtShanghai string
	err := h.pool.QueryRow(ctx, `
		SELECT payload_json::text, to_char(created_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI:SS')
		FROM backend.skin_diaries
		WHERE user_id = $1::uuid AND deleted = false AND (diary_id = $2 OR task_id = $2)
		ORDER BY created_at DESC LIMIT 1`, userID, diaryID).Scan(&payloadText, &createdAtShanghai)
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
	d.AnalyzedAt = resolveLocalDiaryAnalyzedAt(d.AnalyzedAt, createdAtShanghai)
	return h.withStableImages(ctx, userID, d), true, nil
}

func (h *Handler) localByRequest(ctx context.Context, userID string, q byRequestQuery) (*diary, bool, error) {
	if h.pool == nil {
		return nil, false, nil
	}
	var payloadText, createdAtShanghai string
	err := h.pool.QueryRow(ctx, `
		SELECT payload_json::text, to_char(created_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI:SS')
		FROM backend.skin_diaries
		WHERE user_id = $1::uuid AND deleted = false
		  AND (task_id = $2 OR (session_id = $3 AND message_id = $4))
		ORDER BY created_at DESC LIMIT 1`, userID, q.TaskID, q.SessionID, q.MessageID).Scan(&payloadText, &createdAtShanghai)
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
	d.AnalyzedAt = resolveLocalDiaryAnalyzedAt(d.AnalyzedAt, createdAtShanghai)
	return h.withStableImages(ctx, userID, d), true, nil
}
