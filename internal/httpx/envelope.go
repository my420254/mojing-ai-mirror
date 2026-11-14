// Package httpx holds the HTTP conventions copied from HotGo's Mojing router so
// existing clients (mojing_agent, the mini program) see identical responses.
//
// 【架构定位】
// httpx 是 mojing-backend 的 HTTP 协议适配与反腐层（Anti-Corruption Layer）：
// 1. 统一三套响应信封（AppJSON 供微信小程序、JSON 供内部/设备通用接口、AgentJSON 供 mojing_agent 工具回调）；
// 2. 构建标准 Gin 引擎与中间件流水线（Trace -> Recovery -> Metrics -> AccessLog -> CORS -> Timeout）；
// 3. 统一请求绑定校验与中文错误信息翻译（bind.go）；
// 4. 提供健康检查（/health）与 Prometheus 指标暴露（/metrics）。
package httpx

import (
	"errors"
	"net/http"
	"time"

	"github.com/gin-gonic/gin"
	"mojing-backend/internal/platform"
)

// Error is a business error. Code is the stable string clients match on,
// e.g. DEVICE_NOT_FOUND; Kind mirrors the GoFrame code name HotGo returned.
// HTTP overrides the status; business errors stay 400 so existing clients
// keep their current behavior. Dependency failures use 503.
// Error 是领域/HTTP 层统一的业务异常载体，实现标准 error 接口。
type Error struct {
	// Kind 为错误大类（如 "Not Authorized"、"Not Found"、"Validation Failed"、"Internal Error" 等），
	// 在 JSON 信封中直接作为 code 输出，在 AppJSON 中映射为数字业务码。
	Kind string
	// Code 为稳定可读的机器错误码或校验提示文案（如 DEVICE_NOT_FOUND、AGENT_MESSAGE_AUTH_INVALID）。
	Code string
	// HTTP 为可选 HTTP 状态码覆盖值；为 0 时在 JSON 信封中默认返回 400 Bad Request，依赖不可用时设为 503。
	HTTP int
}

// Error 实现内置 error 接口，返回稳定业务码 Code。
func (e *Error) Error() string { return e.Code }

// NotAuthorized 构造未认证/鉴权失败错误（AppJSON 映射为 61）。
func NotAuthorized(code string) *Error { return &Error{Kind: "Not Authorized", Code: code} }

// InvalidParameter 构造参数无效错误（AppJSON 映射为 53）。
func InvalidParameter(code string) *Error { return &Error{Kind: "Invalid Parameter", Code: code} }

// NotFound 构造资源不存在错误（AppJSON 映射为 65）。
func NotFound(code string) *Error { return &Error{Kind: "Not Found", Code: code} }

// Internal 构造内部错误（AppJSON 映射为 50 或 -1）。
func Internal(code string) *Error { return &Error{Kind: "Internal Error", Code: code} }

// Unavailable 构造下游依赖不可用错误（JSON 信封返回 HTTP 503 Service Unavailable，常用于 /health 探针）。
func Unavailable(code string) *Error {
	return &Error{Kind: "Internal Error", Code: code, HTTP: http.StatusServiceUnavailable}
}

// status 计算 JSON 信封在失败时应使用的 HTTP 状态码；未显式覆盖时保持旧版 HotGo 的 400 约定。
func (e *Error) status() int {
	if e.HTTP != 0 {
		return e.HTTP
	}
	return http.StatusBadRequest
}

// asError 通过 errors.As 从错误链中提取 *Error；若为非结构化普通 error（如 sql/网络错误），统一兜底包装为 INTERNAL_ERROR。
func asError(err error) *Error {
	var e *Error
	if errors.As(err, &e) {
		return e
	}
	return Internal("INTERNAL_ERROR")
}

// ShortCode returns the stable business code for logging and legacy envelopes.
// ShortCode 提取错误对应的稳定短码，供日志记录或兼容旧信封格式使用。
func ShortCode(err error) string {
	if err == nil {
		return ""
	}
	return asError(err).Code
}

// JSON writes HotGo's mojingJSON envelope: {code:"OK",message,data,...} on
// success and HTTP 400 with {code:<kind>,message:<code>} on failure.
// JSON 输出通用内部/设备接口信封（格式为 snake_case 的 trace_id 与 RFC3339Nano 时间戳）：
// - 成功：HTTP 200 + {code:"OK", message:"ok", data, trace_id, timestamp}
// - 失败：HTTP e.status()（默认 400，503 表示依赖故障）+ {code:e.Kind, message:e.Code, trace_id, timestamp}，并中止后续处理链。
func JSON(c *gin.Context, data any, err error) {
	if err != nil {
		e := asError(err)
		logFailure(c, err, e)
		c.AbortWithStatusJSON(e.status(), gin.H{
			"code":      e.Kind,
			"message":   e.Code,
			"trace_id":  platform.TraceID(c.Request.Context()),
			"timestamp": now(),
		})
		return
	}
	c.JSON(http.StatusOK, gin.H{
		"code":      "OK",
		"message":   "ok",
		"data":      data,
		"trace_id":  platform.TraceID(c.Request.Context()),
		"timestamp": now(),
	})
}

// AgentJSON writes the {code:0,msg,data} shape that mojing_agent's
// device_status tool parses.
// AgentJSON 输出供 mojing_agent 内部回调与设备状态工具解析的响应信封：
// - 成功：HTTP 200 + {code:0, msg:"ok", data, trace_id, timestamp}
// - 失败：HTTP 400 + {code:-1, msg:e.Code, trace_id, timestamp}
func AgentJSON(c *gin.Context, data any, err error) {
	if err != nil {
		e := asError(err)
		logFailure(c, err, e)
		c.AbortWithStatusJSON(http.StatusBadRequest, gin.H{
			"code":      -1,
			"msg":       e.Code,
			"trace_id":  platform.TraceID(c.Request.Context()),
			"timestamp": now(),
		})
		return
	}
	c.JSON(http.StatusOK, gin.H{
		"code":      0,
		"msg":       "ok",
		"data":      data,
		"trace_id":  platform.TraceID(c.Request.Context()),
		"timestamp": now(),
	})
}

// logFailure 根据错误分类分级记录日志：
// - Internal Error 视为服务端异常，以 ErrorContext 输出原始 err（含包装链）便于排查；
// - 其余业务/校验错误视为客户端问题，以 WarnContext 输出，避免无谓触发 Error 告警噪音。
func logFailure(c *gin.Context, err error, e *Error) {
	logger := loggerFrom(c)
	attrs := []any{"method", c.Request.Method, "path", c.FullPath(), "code", e.Code}
	if e.Kind == "Internal Error" {
		logger.ErrorContext(c.Request.Context(), "request failed", append(attrs, "err", err)...)
		return
	}
	logger.WarnContext(c.Request.Context(), "request rejected", attrs...)
}

// now 返回带纳秒精度的 RFC3339 时间字符串，保持与旧 HotGo 接口时间字段格式一致。
func now() string { return time.Now().Format(time.RFC3339Nano) }
