// Package skinanalysis 负责提供 /api/mojing/skin-analyses 肌肤分析结果查询接口。
// 在三端架构中，mojing_agent 在对话中触发肌肤检测并由下游 Python 服务 skin_processor
// 产出分析内容；本模块作为微信小程序的只读投影层，根据当前登录用户隔离读取
// skin_processor 中的分析记录，并将其归一化为对话卡片模型（cardModel）。
package skinanalysis

import (
	"context"
	"net/url"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/upstream"
)

const (
	// notFound 表示上游 HTTP 404 时返回的业务错误码（无记录或资源不存在）。
	notFound = "SKIN_ANALYSIS_NOT_FOUND"
	// contentNotFound 表示上游返回 200 但结果集中没有任何有效 skin_analysis_result 卡片内容。
	contentNotFound = "SKIN_ANALYSIS_CONTENT_NOT_FOUND"
)

// Handler 持有下游 skin_processor 代理客户端与本地 PG 存储，处理肌肤分析结果查询路由。
type Handler struct {
	processor *upstream.Client
	pool      *pgxpool.Pool
}

// New 构造肌肤分析 HTTP Handler。
func New(processor *upstream.Client) *Handler {
	return &Handler{processor: processor}
}

// Register 将肌肤分析只读查询路由挂载到受 auth.Require 鉴权保护的 /api/mojing 路由组。
// 三个端点分别支持按「对话请求三元组」「后台任务 ID」「分析内容 ID」三种维度检索卡片。
func (h *Handler) Register(g *gin.RouterGroup) {
	g.GET("/skin-analyses/by-request", h.byRequest)
	g.GET("/skin-analyses/by-task/:task_id", h.byTask)
	g.GET("/skin-analyses/:analysis_id", h.detail)
}

// byRequestQuery 绑定按请求上下文查询分析卡片所需的必填参数（全部禁止为空白）。
type byRequestQuery struct {
	TaskID    string `form:"task_id" binding:"notblank"`
	SessionID string `form:"session_id" binding:"notblank"`
	MessageID string `form:"message_id" binding:"notblank"`
}

// byTaskURI 绑定路径参数 task_id。
type byTaskURI struct {
	TaskID string `uri:"task_id" binding:"notblank"`
}

// detailURI 绑定路径参数 analysis_id。
type detailURI struct {
	ID string `uri:"analysis_id" binding:"notblank"`
}

// byRequest 根据 (task_id, session_id, message_id) 与当前登录 user_id 查询对应的分析卡片。
// 常用于小程序对话消息渲染时按消息维度拉取肌肤检测卡片。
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

// byTask 根据后台异步任务 task_id 与当前用户 user_id 查询分析卡片（常见于任务完成回调或进度轮询后拉取）。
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

// detail 根据 analysis_id 查询单条分析卡片详情。
// 兼容下游返回 {"service_content": {...}} 包裹对象或直接返回记录对象两种形态。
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
	if h.pool != nil {
		card, ok, err := h.localByRequest(ctx, userID, q)
		if err != nil {
			return nil, err
		}
		if !ok || card == nil {
			return nil, httpx.NotFound(notFound)
		}
		return card, nil
	}
	if !h.processor.Configured() {
		return nil, httpx.NotFound(notFound)
	}
	doc, err := h.processor.Get(ctx, upstream.Request{
		Path:     "/skin-analysis/service-contents",
		Query:    url.Values{"task_id": {q.TaskID}, "user_id": {userID}, "session_id": {q.SessionID}, "message_id": {q.MessageID}},
		NotFound: notFound,
	})
	return firstCardOf(doc, err)
}

func (h *Handler) cardByTask(ctx context.Context, userID, taskID string) (*cardModel, error) {
	if h.pool != nil {
		card, ok, err := h.localByTask(ctx, userID, taskID)
		if err != nil {
			return nil, err
		}
		if !ok || card == nil {
			return nil, httpx.NotFound(notFound)
		}
		return card, nil
	}
	if !h.processor.Configured() {
		return nil, httpx.NotFound(notFound)
	}
	doc, err := h.processor.Get(ctx, upstream.Request{
		Path:       "/skin-analysis/service-contents/by-task/{task_id}",
		PathParams: map[string]string{"task_id": taskID},
		Query:      url.Values{"user_id": {userID}},
		NotFound:   notFound,
	})
	return firstCardOf(doc, err)
}

func (h *Handler) cardByID(ctx context.Context, userID, analysisID string) (*cardModel, error) {
	if h.pool != nil {
		card, ok, err := h.localDetail(ctx, userID, analysisID)
		if err != nil {
			return nil, err
		}
		if !ok || card == nil {
			return nil, httpx.NotFound(notFound)
		}
		return card, nil
	}
	if !h.processor.Configured() {
		return nil, httpx.NotFound(notFound)
	}
	doc, err := h.processor.Get(ctx, upstream.Request{
		Path:       "/skin-analysis/service-contents/{id}",
		PathParams: map[string]string{"id": analysisID},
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
}

// firstCardOf 是辅助适配器：若上游调用失败直接透传 err，否则提取第一张有效分析卡片。
func firstCardOf(doc gjson.Result, err error) (*cardModel, error) {
	if err != nil {
		return nil, err
	}
	return firstCard(doc), nil
}

// serve 是统一执行模板：
// 1. 校验 skin_processor 上游客户端是否已配置 BaseURL；
// 2. 从认证中间件注入的上下文读取当前用户 UserID（防止越权访问他人数据）；
// 3. 若未查到有效卡片（err == nil && card == nil），统一补齐 SKIN_ANALYSIS_CONTENT_NOT_FOUND 错误；
// 4. 统一通过 httpx.AppJSON 写入 HotGo 兼容信封。
func (h *Handler) serve(c *gin.Context, fetch func(context.Context, string) (*cardModel, error)) {
	if h.pool == nil && !h.processor.Configured() {
		httpx.AppJSON(c, nil, h.processor.NotConfigured())
		return
	}
	card, err := fetch(c.Request.Context(), auth.Current(c).UserID)
	if err == nil && card == nil {
		err = httpx.NotFound(contentNotFound)
	}
	httpx.AppJSON(c, card, err)
}
