// Package behavior 实现 App/小程序前端用户行为埋点的批量采集接口（POST /api/v1/app-events/batch）：
//  1. 在 HTTP 入口层通过 http.MaxBytesReader 严格限制单次请求体上限为 512 KiB，防止超大 JSON 攻击打满内存；
//  2. 在 Service 层逐条解码、规范化并执行严格 Schema/业务语义校验，隔离单条脏数据与批次级参数错误；
//  3. 在 PostgreSQL 存储层利用 pgx.Batch 管线批量执行 INSERT ... ON CONFLICT (event_id) DO NOTHING，
//     实现基于客户端全局唯一 event_id 的幂等去重入库，并返回 accepted_count / duplicate_count / rejected 统计。
package behavior

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"net/http"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
)

// appBehaviorMaxBodyBytes 限制行为上报批量接口的单次 HTTP 请求体最大字节数（512 KiB）。
const appBehaviorMaxBodyBytes int64 = 512 * 1024

// Register mounts POST /v1/app-events/batch on an authenticated /api group.
// Register 将行为埋点批量上报路由挂载到已开启 auth.Require 鉴权的路由组上，
// 并为该路由组挂载 limitRequestBody 请求体大小保护中间件。
func Register(g *gin.RouterGroup, svc *Service) {
	g.Use(limitRequestBody)
	g.POST("/v1/app-events/batch", batch(svc))
}

// batchBody 定义批量行为埋点 JSON 请求体；使用 json.RawMessage 延迟反序列化单条事件，
// 使得单条事件格式损坏或体积超限时仅拒收该条事件，而不影响同批其余合法事件的入库。
type batchBody struct {
	Events []json.RawMessage `json:"events"`
}

// batch 处理 POST /v1/app-events/batch 请求：
// 绑定外层 events 切片后提取已鉴权的用户 ID 与链路追踪头 X-Trace-Id，委托 Service.Batch 执行校验与批量入库。
func batch(svc *Service) gin.HandlerFunc {
	return func(c *gin.Context) {
		var body batchBody
		if err := c.ShouldBindJSON(&body); err != nil {
			httpx.AppJSON(c, nil, httpx.BindError(err))
			return
		}
		user := auth.Current(c)
		result, err := svc.Batch(c.Request.Context(), user.UserID, c.GetHeader("X-Trace-Id"), body.Events)
		httpx.AppJSON(c, result, err)
	}
}

// limitRequestBody Gin 中间件：使用 http.MaxBytesReader 对请求体进行有界读取（上限 512 KiB）。
//   - 若触发 *http.MaxBytesError 超限错误，立即返回 HTTP 413 Request Entity Too Large 并中止链；
//   - 若为其他读取异常（如连接中断），返回 HTTP 400 Bad Request；
//   - 读取成功后关闭原流并将内存字节重新包装为 io.NopCloser 写回 c.Request.Body 与 ContentLength，
//     保证下游 c.ShouldBindJSON 可完整消费请求体。
func limitRequestBody(c *gin.Context) {
	limited := http.MaxBytesReader(c.Writer, c.Request.Body, appBehaviorMaxBodyBytes)
	body, err := io.ReadAll(limited)
	if err != nil {
		status := http.StatusBadRequest
		var maxBytesError *http.MaxBytesError
		if errors.As(err, &maxBytesError) {
			status = http.StatusRequestEntityTooLarge
		}
		c.AbortWithStatus(status)
		return
	}
	_ = c.Request.Body.Close()
	c.Request.Body = io.NopCloser(bytes.NewReader(body))
	c.Request.ContentLength = int64(len(body))
	c.Next()
}
