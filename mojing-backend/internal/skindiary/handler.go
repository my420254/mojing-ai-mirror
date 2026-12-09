// Package skindiary serves read-only /api/mojing/skin-diaries queries from backend.skin_diaries
// and rewrites temporary TOS image URLs to stable asset links via media.Stable.
package skindiary

import (
	"cmp"
	"context"
	"errors"
	"strings"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/media"
)

const (
	notFound        = "SKIN_DIARY_NOT_FOUND"
	contentNotFound = "SKIN_DIARY_CONTENT_NOT_FOUND"
)

type Handler struct {
	pool   *pgxpool.Pool
	stable *media.Stable
}

func New(pool *pgxpool.Pool, stable *media.Stable) *Handler {
	return &Handler{pool: pool, stable: stable}
}

func (h *Handler) WithStore(pool *pgxpool.Pool) *Handler {
	h.pool = pool
	return h
}

func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/skin-diaries/by-request", h.byRequest)
	g.GET("/skin-diaries/latest", h.latest)
	g.GET("/skin-diaries/history", h.history)
	g.GET("/skin-diaries/:diary_id", h.detail)
}

type byRequestQuery struct {
	TaskID    string `form:"task_id" binding:"notblank"`
	SessionID string `form:"session_id" binding:"notblank"`
	MessageID string `form:"message_id" binding:"notblank"`
}

type historyQuery struct {
	PageNo   int `form:"pageNo,default=1" binding:"min=1"`
	PageSize int `form:"pageSize,default=20" binding:"min=1,max=100"`
}

type detailURI struct {
	ID string `uri:"diary_id" binding:"notblank"`
}

func (h *Handler) byRequest(c *gin.Context) {
	var q byRequestQuery
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		return h.fetchOne(ctx, userID, `
			SELECT payload_json::text, to_char(created_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI:SS')
			FROM backend.skin_diaries
			WHERE user_id = $1::uuid AND deleted = false
			  AND (task_id = $2 OR (session_id = $3 AND message_id = $4))
			ORDER BY created_at DESC LIMIT 1`,
			q.TaskID, q.SessionID, q.MessageID)
	})
}

func (h *Handler) latest(c *gin.Context) {
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		page, err := h.list(ctx, userID, 1, 0)
		if err != nil {
			return nil, err
		}
		if len(page.List) == 0 {
			return struct{}{}, nil
		}
		return page.List[0], nil
	})
}

func (h *Handler) history(c *gin.Context) {
	var q historyQuery
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		return h.list(ctx, userID, q.PageSize, (q.PageNo-1)*q.PageSize)
	})
}

func (h *Handler) detail(c *gin.Context) {
	var uri detailURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		return h.fetchOne(ctx, userID, `
			SELECT payload_json::text, to_char(created_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI:SS')
			FROM backend.skin_diaries
			WHERE user_id = $1::uuid AND deleted = false AND (diary_id = $2 OR task_id = $2)
			ORDER BY created_at DESC LIMIT 1`,
			uri.ID)
	})
}

func (h *Handler) serve(c *gin.Context, fetch func(context.Context, string) (any, error)) {
	if h.pool == nil {
		httpx.AppJSON(c, nil, httpx.Unavailable("SKIN_DIARY_STORE_UNAVAILABLE"))
		return
	}
	data, err := fetch(c.Request.Context(), auth.Current(c).UserID)
	httpx.AppJSON(c, data, err)
}

func (h *Handler) fetchOne(ctx context.Context, userID, sql string, extraArgs ...any) (*diary, error) {
	args := append([]any{userID}, extraArgs...)
	var payloadText, createdAtShanghai string
	err := h.pool.QueryRow(ctx, sql, args...).Scan(&payloadText, &createdAtShanghai)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, httpx.NotFound(notFound)
	}
	if err != nil {
		return nil, err
	}
	d := fromRecord(gjson.Parse(payloadText))
	if d == nil {
		return nil, httpx.NotFound(contentNotFound)
	}
	d.AnalyzedAt = resolveLocalDiaryAnalyzedAt(d.AnalyzedAt, createdAtShanghai)
	return h.withStableImages(ctx, userID, d), nil
}

func (h *Handler) list(ctx context.Context, userID string, limit, offset int) (*history, error) {
	var total int
	if err := h.pool.QueryRow(ctx, `
		SELECT count(*) FROM backend.skin_diaries
		WHERE user_id = $1::uuid AND deleted = false`, userID).Scan(&total); err != nil {
		return nil, err
	}
	if total == 0 {
		return &history{List: []*diary{}, Total: 0}, nil
	}
	rows, err := h.pool.Query(ctx, `
		SELECT diary_id, payload_json::text, to_char(created_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI:SS')
		FROM backend.skin_diaries
		WHERE user_id = $1::uuid AND deleted = false
		ORDER BY created_at DESC
		LIMIT $2 OFFSET $3`, userID, limit, offset)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	list := make([]*diary, 0, limit)
	for rows.Next() {
		var diaryID, payloadText, createdAtShanghai string
		if err := rows.Scan(&diaryID, &payloadText, &createdAtShanghai); err != nil {
			return nil, err
		}
		if d := fromRecord(gjson.Parse(payloadText)); d != nil {
			d.ID = cmp.Or(d.ID, diaryID)
			d.ContentID = cmp.Or(d.ContentID, diaryID)
			d.AnalyzedAt = resolveLocalDiaryAnalyzedAt(d.AnalyzedAt, createdAtShanghai)
			list = append(list, h.withStableImages(ctx, userID, d))
		}
	}
	return &history{List: list, Total: total}, rows.Err()
}

func (h *Handler) withStableImages(ctx context.Context, userID string, d *diary) *diary {
	h.stable.Rewrite(ctx, userID, d.SourceImageURLs)
	return d
}

func resolveLocalDiaryAnalyzedAt(rawAnalyzedAt, dbCreatedAtShanghai string) string {
	raw := strings.TrimSpace(rawAnalyzedAt)
	created := strings.TrimSpace(dbCreatedAtShanghai)
	if raw == "" {
		return created
	}
	if created != "" && (len(raw) == 10 || strings.HasSuffix(raw, "00:00:00")) {
		return created
	}
	return raw
}
