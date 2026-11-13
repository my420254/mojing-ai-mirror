// Package httpx holds the HTTP conventions copied from HotGo's Mojing router so
// existing clients (mojing_agent, the mini program) see identical responses.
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
type Error struct {
	Kind string
	Code string
	HTTP int
}

func (e *Error) Error() string { return e.Code }

func NotAuthorized(code string) *Error    { return &Error{Kind: "Not Authorized", Code: code} }
func InvalidParameter(code string) *Error { return &Error{Kind: "Invalid Parameter", Code: code} }
func NotFound(code string) *Error         { return &Error{Kind: "Not Found", Code: code} }
func Internal(code string) *Error         { return &Error{Kind: "Internal Error", Code: code} }
func Unavailable(code string) *Error {
	return &Error{Kind: "Internal Error", Code: code, HTTP: http.StatusServiceUnavailable}
}

func (e *Error) status() int {
	if e.HTTP != 0 {
		return e.HTTP
	}
	return http.StatusBadRequest
}

func asError(err error) *Error {
	var e *Error
	if errors.As(err, &e) {
		return e
	}
	return Internal("INTERNAL_ERROR")
}

// ShortCode returns the stable business code for logging and legacy envelopes.
func ShortCode(err error) string {
	if err == nil {
		return ""
	}
	return asError(err).Code
}

// JSON writes HotGo's mojingJSON envelope: {code:"OK",message,data,...} on
// success and HTTP 400 with {code:<kind>,message:<code>} on failure.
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

func logFailure(c *gin.Context, err error, e *Error) {
	logger := loggerFrom(c)
	attrs := []any{"method", c.Request.Method, "path", c.FullPath(), "code", e.Code}
	if e.Kind == "Internal Error" {
		logger.ErrorContext(c.Request.Context(), "request failed", append(attrs, "err", err)...)
		return
	}
	logger.WarnContext(c.Request.Context(), "request rejected", attrs...)
}

func now() string { return time.Now().Format(time.RFC3339Nano) }
