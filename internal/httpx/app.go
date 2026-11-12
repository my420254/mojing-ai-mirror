package httpx

import (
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
const (
	codeOK                       = 0
	codeUncoded                  = -1
	codeInternal                 = 50
	codeValidationFailed         = 51
	codeInvalidParameter         = 53
	codeNotAuthorized            = 61
	codeNotFound                 = 65
	codeBusinessValidationFailed = 300
)

// concealedMessage is the text HotGo showed for errors it did not classify.
const concealedMessage = "操作失败，请稍后重试！~"

// appResponses counts app API answers by business code. The HTTP status is
// always 200 here, so mojing_http_requests_total alone cannot show an error
// rate; alert on code!="0" from this series instead.
var appResponses = promauto.NewCounterVec(prometheus.CounterOpts{
	Name: "mojing_app_responses_total",
	Help: "App API responses by route and business code.",
}, []string{"route", "code"})

func Validation(message string) *Error { return &Error{Kind: "Validation Failed", Code: message} }
func Business(code string) *Error      { return &Error{Kind: "Business Validation Failed", Code: code} }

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
	e := asError(err)
	logFailure(c, err, e)
	code := e.appCode()
	if e.Kind == "Internal Error" && e.Code == "INTERNAL_ERROR" {
		code, body["message"] = codeUncoded, concealedMessage
	} else {
		body["message"] = e.Code
	}
	body["code"] = code
	appResponses.WithLabelValues(c.FullPath(), strconv.Itoa(code)).Inc()
	c.AbortWithStatusJSON(http.StatusOK, body)
}
