// Package skindiary 负责提供 /api/mojing/skin-diaries 肌肤日记查询接口。
// 在三端架构中，skin_diary Python 服务负责生成与持久化每日肌肤日记；
// 本包负责两件事：
//  1. 跨版本协议兼容：通过 upstream.Client.GetFirst 优先读取 /render-views，
//     若遇 404 则无缝回退旧版 /service-contents；
//  2. 媒体链接持久化重写：内容服务返回的源图往往是会过期的预签名 TOS URL，
//     本包通过 media.Stable.Rewrite 反查 backend.media_assets 将其原地替换为稳定的永久资源链接。
package skindiary

import (
	"context"
	"net/url"
	"strconv"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/media"
	"mojing-backend/internal/upstream"
)

const (
	// notFound 表示日记服务本身未找到指定记录（HTTP 404）。
	notFound = "SKIN_DIARY_NOT_FOUND"
	// contentNotFound 表示虽然请求成功但未解析出有效的肌肤日记正文内容。
	contentNotFound = "SKIN_DIARY_CONTENT_NOT_FOUND"
)

// Handler 封装 skin_diary 上游客户端、本地 PG 存储与稳定媒体 URL 重写器。
type Handler struct {
	diary  *upstream.Client
	stable *media.Stable
	pool   *pgxpool.Pool
}

// New 构造肌肤日记 Handler。
func New(diary *upstream.Client, stable *media.Stable) *Handler {
	return &Handler{diary: diary, stable: stable}
}

// Register 将肌肤日记只读路由挂载到受 auth.Require 保护的 /api/mojing 路由组。
func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/skin-diaries/by-request", h.byRequest)
	g.GET("/skin-diaries/latest", h.latest)
	g.GET("/skin-diaries/history", h.history)
	g.GET("/skin-diaries/:diary_id", h.detail)
}

// byRequestQuery 绑定按对话上下文三元组查询肌肤日记的必填参数。
type byRequestQuery struct {
	TaskID    string `form:"task_id" binding:"notblank"`
	SessionID string `form:"session_id" binding:"notblank"`
	MessageID string `form:"message_id" binding:"notblank"`
}

// historyQuery 绑定历史分页查询参数。PageNo 从 1 开始，PageSize 范围 [1, 100]。
type historyQuery struct {
	PageNo   int `form:"pageNo,default=1" binding:"min=1"`
	PageSize int `form:"pageSize,default=20" binding:"min=1,max=100"`
}

// detailURI 绑定路径参数 diary_id。
type detailURI struct {
	ID string `uri:"diary_id" binding:"notblank"`
}

// byRequest 按 (task_id, session_id, message_id) 与当前登录 user_id 查询对应的肌肤日记。
// 先尝试 /render-views/by-request，若 404 自动回退 /service-contents/by-request，并对图片 URL 执行稳定链接重写。
func (h *Handler) byRequest(c *gin.Context) {
	var q byRequestQuery
	if err := c.ShouldBindQuery(&q); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.pool != nil {
			d, ok, err := h.localByRequest(ctx, userID, q)
			if err != nil {
				return nil, err
			}
			if !ok || d == nil {
				return nil, httpx.NotFound(notFound)
			}
			return d, nil
		}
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

// latest 返回当前用户最新一条肌肤日记；若用户尚无任何日记记录，按前端约定返回空 JSON 对象 {}。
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

// history 分页查询当前用户的历史肌肤日记列表（将 pageNo/pageSize 换算为 limit/offset）。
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

// detail 根据 diary_id 查询单条肌肤日记详情，兼容新版 /render-views/{id} 与旧版 /service-contents/{id}。
func (h *Handler) detail(c *gin.Context) {
	var uri detailURI
	if err := c.ShouldBindUri(&uri); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	h.serve(c, func(ctx context.Context, userID string) (any, error) {
		if h.pool != nil {
			d, ok, err := h.localDetail(ctx, userID, uri.ID)
			if err != nil {
				return nil, err
			}
			if !ok || d == nil {
				return nil, httpx.NotFound(notFound)
			}
			return d, nil
		}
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

// list 读取一页肌肤日记列表并统一改写所有条目的源图片 URL。
// 总条数按 total -> count -> len(page.List) 顺序兜底。
func (h *Handler) list(ctx context.Context, userID string, limit, offset int) (*history, error) {
	if h.pool != nil {
		page, ok, err := h.localList(ctx, userID, limit, offset)
		if err != nil {
			return nil, err
		}
		if !ok || page == nil {
			return &history{List: []*diary{}, Total: 0}, nil
		}
		return page, nil
	}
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

// withStableImages 原地替换日记中临时签名的 TOS 图片链接为永久稳定地址。
func (h *Handler) withStableImages(ctx context.Context, userID string, d *diary) *diary {
	h.stable.Rewrite(ctx, userID, d.SourceImageURLs)
	return d
}

// serve 是肌肤日记通用执行模板：校验客户端配置、读取鉴权用户并输出 AppJSON 响应。
func (h *Handler) serve(c *gin.Context, fetch func(context.Context, string) (any, error)) {
	if h.pool == nil && !h.diary.Configured() {
		httpx.AppJSON(c, nil, h.diary.NotConfigured())
		return
	}
	data, err := fetch(c.Request.Context(), auth.Current(c).UserID)
	httpx.AppJSON(c, data, err)
}
