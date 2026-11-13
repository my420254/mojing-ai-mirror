// Package skindiary serves /api/mojing/skin-diaries: the skin diary service's
// daily entries for the current user, with signed image links replaced by the
// user's stable media URLs.
package skindiary

import (
	"context"
	"net/url"
	"strconv"
	"strings"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/jsonx"
	"mojing-backend/internal/media"
	"mojing-backend/internal/upstream"
)

const (
	notFound        = "SKIN_DIARY_NOT_FOUND"
	contentNotFound = "SKIN_DIARY_CONTENT_NOT_FOUND"
)

type Handler struct {
	auth   *auth.Authenticator
	diary  *upstream.Client
	stable *media.Stable
}

func New(authn *auth.Authenticator, diary *upstream.Client, stable *media.Stable) *Handler {
	return &Handler{auth: authn, diary: diary, stable: stable}
}

// Register mounts the routes on the /api/mojing group.
func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/skin-diaries/by-request", h.byRequest)
	g.GET("/skin-diaries/latest", h.latest)
	g.GET("/skin-diaries/history", h.history)
	g.GET("/skin-diaries/:diary_id", h.detail)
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
	h.serve(c, nil, func(ctx context.Context, userID string) (any, error) {
		q := url.Values{
			"task_id":    {strings.TrimSpace(req.TaskID)},
			"user_id":    {userID},
			"session_id": {strings.TrimSpace(req.SessionID)},
			"message_id": {strings.TrimSpace(req.MessageID)},
		}
		raw, err := h.diary.GetJSONFallback(ctx, []string{"/render-views/by-request", "/service-contents/by-request"}, q, notFound)
		if err != nil {
			return nil, err
		}
		for _, found := range contentsFromRaw(raw) {
			return h.diaryFor(ctx, userID, found), nil
		}
		return nil, httpx.NotFound(contentNotFound)
	})
}

// latest answers {} when the user has no diary yet.
func (h *Handler) latest(c *gin.Context) {
	h.serve(c, nil, func(ctx context.Context, userID string) (any, error) {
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

// history pages with pageNo (from 1) and pageSize (20 by default, at most
// 100); unparsable values count as unset.
func (h *Handler) history(c *gin.Context) {
	pageNo := max(httpx.QueryInt(c, "pageNo"), 1)
	pageSize := boundedLimit(httpx.QueryInt(c, "pageSize"))
	h.serve(c, nil, func(ctx context.Context, userID string) (any, error) {
		return h.list(ctx, userID, pageSize, (pageNo-1)*pageSize)
	})
}

func (h *Handler) detail(c *gin.Context) {
	id := strings.TrimSpace(c.Param("diary_id"))
	var argErr error
	if id == "" {
		argErr = httpx.InvalidParameter("SKIN_DIARY_CONTENT_ID_REQUIRED")
	}
	h.serve(c, argErr, func(ctx context.Context, userID string) (any, error) {
		escaped := url.PathEscape(id)
		raw, err := h.diary.GetJSONFallback(ctx, []string{"/render-views/" + escaped, "/service-contents/" + escaped}, url.Values{"user_id": {userID}}, contentNotFound)
		if err != nil {
			return nil, err
		}
		found := contentFromRecord(jsonx.Map(raw, "render_view", "service_content"))
		if found == nil {
			found = contentFromRecord(raw)
		}
		if found == nil {
			return nil, httpx.NotFound(contentNotFound)
		}
		return h.diaryFor(ctx, userID, found), nil
	})
}

// list reads one page; the total is the service's total or count, else the
// number of diaries on the page.
func (h *Handler) list(ctx context.Context, userID string, limit, offset int) (*history, error) {
	q := url.Values{
		"user_id": {userID},
		"limit":   {strconv.Itoa(boundedLimit(limit))},
		"offset":  {strconv.Itoa(max(offset, 0))},
	}
	raw, err := h.diary.GetJSONFallback(ctx, []string{"/render-views", "/service-contents"}, q, notFound)
	if err != nil {
		return nil, err
	}
	contents := contentsFromRaw(raw)
	page := &history{List: make([]*diary, 0, len(contents)), Total: jsonx.Int(raw, "total", "count")}
	for _, found := range contents {
		page.List = append(page.List, h.diaryFor(ctx, userID, found))
	}
	if page.Total == 0 {
		page.Total = len(page.List)
	}
	return page, nil
}

func (h *Handler) diaryFor(ctx context.Context, userID string, found *content) *diary {
	d := diaryFromContent(found)
	h.stable.URLs(ctx, userID, d.SourceImageURLs)
	return d
}

// serve checks in HotGo's order: token, argument, service configuration, then
// the service's answer.
func (h *Handler) serve(c *gin.Context, argErr error, fetch func(context.Context, string) (any, error)) {
	user, err := h.auth.Authenticate(c.Request.Context(), c.GetHeader("Authorization"))
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if argErr != nil {
		httpx.AppJSON(c, nil, argErr)
		return
	}
	if !h.diary.Configured() {
		httpx.AppJSON(c, nil, h.diary.NotConfigured())
		return
	}
	data, err := fetch(c.Request.Context(), strings.TrimSpace(user.UserID))
	httpx.AppJSON(c, data, err)
}

func boundedLimit(limit int) int {
	if limit <= 0 {
		return 20
	}
	return min(limit, 100)
}
