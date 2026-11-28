package httpx

import (
	"errors"
	"net/http"
	"strconv"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
	"mojing-backend/internal/platform"
)

// GoFrame gcode numbers HotGo's app API returned. The mini program matches
// on code === 0 for success and on 61 to refresh its token.
// 兼容旧版 HotGo（GoFrame gcode）的业务状态码常量：
// 微信小程序端强依赖 code === 0 判定成功，以及 code === 61 触发静默刷新 Token。
const (
	// codeOK 请求成功。
	codeOK = 0
	// codeUncoded 未分类的内部错误（不向客户端暴露底层错误细节，配合 concealedMessage 使用）。
	codeUncoded = -1
	// codeInternal 内部服务错误（对应 Kind="Internal Error" 且带有明确稳定错误码的场景）。
	codeInternal = 50
	// codeValidationFailed 参数校验失败（如 Gin ShouldBind 翻译后的中文错误提示）。
	codeValidationFailed = 51
	// codeInvalidParameter 参数值非法（如业务语义参数错误）。
	codeInvalidParameter = 53
	// codeNotAuthorized 未认证/登录态过期（小程序前端匹配 61 自动触发 refresh token）。
	codeNotAuthorized = 61
	// codeNotFound 目标资源不存在（如设备、会话、任务未找到）。
	codeNotFound = 65
	// codeBusinessValidationFailed 业务规则校验失败（如状态机流转不允许）。
	codeBusinessValidationFailed = 300
)

// concealedMessage is the text HotGo showed for errors it did not classify.
// concealedMessage 用于对未知内部错误进行脱敏兜底展示，避免向前端泄漏数据库/堆栈等内部报错。
const concealedMessage = "操作失败，请稍后重试！~"

// appResponses counts app API answers by business code. The HTTP status is
// always 200 here, so mojing_http_requests_total alone cannot show an error
// rate; alert on code!="0" from this series instead.
// appResponses 按路由模板（route）和业务码（code）统计小程序 API 响应次数。
// 由于小程序信封即使发生业务错误也统一返回 HTTP 200，HTTP 层指标无法区分业务失败，
// 因此生产告警必须监控该指标中 code!="0" 的比例。
var appResponses = promauto.NewCounterVec(prometheus.CounterOpts{
	Name: "mojing_app_responses_total",
	Help: "App API responses by route and business code.",
}, []string{"route", "code"})

// Validation 构造参数校验失败错误（映射到 AppJSON 业务码 51）。
func Validation(message string) *Error { return &Error{Kind: "Validation Failed", Code: message} }

// Business 构造业务规则校验失败错误（映射到 AppJSON 业务码 300）。
func Business(code string) *Error { return &Error{Kind: "Business Validation Failed", Code: code} }

// appCode 将统一的领域错误 Kind 映射为兼容 HotGo/GoFrame 的数字业务码。
func (e *Error) appCode() int {
	switch e.Kind {
	case "Not Authorized":
		return codeNotAuthorized
	case "Not Found":
		return codeNotFound
	case "Validation Failed":
		return codeValidationFailed
	case "Invalid Parameter":
		return codeInvalidParameter
	case "Business Validation Failed":
		return codeBusinessValidationFailed
	}
	return codeInternal
}

// AppJSON writes HotGo's app envelope used under /api/mojing:
// {code, message, data, timestamp, traceID}. Errors are HTTP 200 with a
// non-zero code, as the mini program expects; unclassified errors are logged
// and reach the client only as concealedMessage.
// AppJSON 输出微信小程序端（/api/mojing/*）专用的统一响应信封：
//   - 成功时：HTTP 200，code=0，message="操作成功"，携带 data、秒级 timestamp、traceID；
//   - 失败时：仍返回 HTTP 200，但写入非 0 业务码（50/51/53/61/65/300/-1），并调用 c.AbortWithStatusJSON 终止后续链；
//   - 对未分类内部错误（Internal Error + INTERNAL_ERROR），强行转换为 code=-1 与脱敏提示语 concealedMessage。
func AppJSON(c *gin.Context, data any, err error) {
	body := gin.H{
		"timestamp": time.Now().Unix(),
		"traceID":   platform.TraceID(c.Request.Context()),
	}
	if err == nil {
		body["code"], body["message"], body["data"] = codeOK, "操作成功", data
		appResponses.WithLabelValues(c.FullPath(), "0").Inc()
		c.JSON(http.StatusOK, body)
		return
	}
	// 将任意 Go error 归一为 *httpx.Error 并写入结构化日志（内部错打 Error，业务错打 Warn）。
	e := asError(err)
	logFailure(c, err, e)
	code := e.appCode()
	if e.Kind == "Internal Error" && e.Code == "INTERNAL_ERROR" {
		// 隐藏未显式归类的原始系统错误，防止泄漏敏感信息。
		code, body["message"] = codeUncoded, concealedMessage
	} else {
		body["message"] = e.Code
	}
	body["code"] = code
	appResponses.WithLabelValues(c.FullPath(), strconv.Itoa(code)).Inc()
	c.AbortWithStatusJSON(http.StatusOK, body)
}

// IsNotFound reports whether err represents a 404/Not Found domain error.
// IsNotFound 判断 err 链中是否包含 Kind 为 "Not Found" 的 *Error（常用于 cache.GetOrLoadJSON 触发空值哨兵缓存）。
func IsNotFound(err error) bool {
	var e *Error
	return errors.As(err, &e) && e.Kind == "Not Found"
}

// RateLimitedJSON aborts with HTTP 429 Too Many Requests using the standard app envelope.
// RateLimitedJSON 在限流拦截时向客户端返回 HTTP 429 状态码以及结构一致的小程序响应信封，并记录指标。
func RateLimitedJSON(c *gin.Context) {
	route := c.FullPath()
	if route == "" {
		// 若限流挂在全局或未命中路由模板时，回退使用原始 URL Path 防止指标标签为空。
		route = c.Request.URL.Path
	}
	appResponses.WithLabelValues(route, "429").Inc()
	c.AbortWithStatusJSON(http.StatusTooManyRequests, gin.H{
		"code":      http.StatusTooManyRequests,
		"message":   "RATE_LIMIT_EXCEEDED",
		"data":      nil,
		"timestamp": time.Now().Unix(),
		"traceID":   platform.TraceID(c.Request.Context()),
	})
}
