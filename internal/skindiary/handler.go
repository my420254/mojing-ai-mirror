// Package skindiary serves /api/mojing/skin-diaries: the skin diary service's
// daily entries for the current user, with signed image links replaced by the
// user's stable media URLs.
package skindiary

import (
	"context"
	"net/url"
	"strconv"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/media"
	"mojing-backend/internal/upstream"
)

const (
	notFound        = "SKIN_DIARY_NOT_FOUND"
	contentNotFound = "SKIN_DIARY_CONTENT_NOT_FOUND"
)

type Handler struct {
	diary  *upstream.Client
	stable *media.Stable
}

func New(diary *upstream.Client, stable *media.Stable) *Handler {
	return &Handler{diary: diary, stable: stable}
}

// Register mounts the routes on a /api/mojing group guarded by auth.Require.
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
		doc, err := h.diary.GetFirst(ctx, []string{"/render-views/by-request", "/service-contents/by-request"}, upstream.Request{
			Query:    url.Values{"task_id": {q.TaskID}, "user_id": {userID}, "session_id": {q.SessionID}, "message_id": {q.MessageID}},
			NotFound: notFound,
		})
		if err != nil {
			return nil, err
		}
		found := diaries(doc)
		if len(found) == 0 {
			return nil, httpx.NotFound(contentNotFound)
		}
		return h.withStableImages(ctx, userID, found[0]), nil
	})
}

// latest answers {} when the user has no diary yet.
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
		doc, err := h.diary.GetFirst(ctx, []string{"/render-views/{id}", "/service-contents/{id}"}, upstream.Request{
			PathParams: map[string]string{"id": uri.ID},
			Query:      url.Values{"user_id": {userID}},
			NotFound:   contentNotFound,
		})
		if err != nil {
			return nil, err
		}
		found := fromRecord(upstream.Object(doc, "render_view", "service_content"))
		if found == nil {
			found = fromRecord(doc)
		}
		if found == nil {
			return nil, httpx.NotFound(contentNotFound)
		}
		return h.withStableImages(ctx, userID, found), nil
	})
}

// list reads one page; the total is the service's total or count, else the
// number of diaries on the page.
func (h *Handler) list(ctx context.Context, userID string, limit, offset int) (*history, error) {
	doc, err := h.diary.GetFirst(ctx, []string{"/render-views", "/service-contents"}, upstream.Request{
		Query:    url.Values{"user_id": {userID}, "limit": {strconv.Itoa(limit)}, "offset": {strconv.Itoa(offset)}},
		NotFound: notFound,
	})
	if err != nil {
		return nil, err
	}
	page := &history{List: diaries(doc)}
	for _, d := range page.List {
		h.withStableImages(ctx, userID, d)
	}
	page.Total = int(doc.Get("total").Int())
	if page.Total == 0 {
		page.Total = int(doc.Get("count").Int())
	}
	if page.Total == 0 {
		page.Total = len(page.List)
	}
	return page, nil
}

func (h *Handler) withStableImages(ctx context.Context, userID string, d *diary) *diary {
	h.stable.Rewrite(ctx, userID, d.SourceImageURLs)
	return d
}

func (h *Handler) serve(c *gin.Context, fetch func(context.Context, string) (any, error)) {
	if !h.diary.Configured() {
		httpx.AppJSON(c, nil, h.diary.NotConfigured())
		return
	}
	data, err := fetch(c.Request.Context(), auth.Current(c).UserID)
	httpx.AppJSON(c, data, err)
}
