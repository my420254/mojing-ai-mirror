package httpx

import (
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"
)

type probeURI struct {
	Action string `uri:"action" binding:"oneof=retry cancel dismiss"`
}

type probeBody struct {
	Key string `json:"idempotency_key" binding:"notblank,max=5"`
}

func TestBindErrorUsesWireNamesAndTranslations(t *testing.T) {
	gin.SetMode(gin.TestMode)
	cases := []struct{ action, body, want string }{
		{"retry", `{"idempotency_key":"k1"}`, ""},
		{"explode", `{"idempotency_key":"k"}`, "action必须是[retry cancel dismiss]中的一个"},
		{"retry", `{}`, "idempotency_key不能为空"},
		{"retry", `{"idempotency_key":"   "}`, "idempotency_key不能为空"},
		{"retry", `{"idempotency_key":"123456"}`, "idempotency_key长度不能超过5个字符"},
		{"retry", `{broken`, "请求参数格式错误"},
		{"retry", `{"idempotency_key":5}`, "请求参数格式错误"},
	}
	for _, tc := range cases {
		c, _ := gin.CreateTestContext(httptest.NewRecorder())
		c.Request = httptest.NewRequest("POST", "/x", strings.NewReader(tc.body))
		c.Params = gin.Params{{Key: "action", Value: tc.action}}
		var uri probeURI
		var body probeBody
		err := c.ShouldBindUri(&uri)
		if err == nil {
			err = c.ShouldBindJSON(&body)
		}
		got := ""
		if err != nil {
			got = BindError(err).Error()
		}
		if got != tc.want {
			t.Errorf("%s %s: got %q, want %q", tc.action, tc.body, got, tc.want)
		}
	}
}
