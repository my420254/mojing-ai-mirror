package httpx

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"
)

type bindProbe struct {
	Action string `uri:"action" binding:"oneof=retry cancel dismiss"`
	Key    string `json:"idempotency_key" form:"idempotency_key" binding:"required,max=5"`
}

func bindRequest(t *testing.T, action, query, body string) (bindProbe, error) {
	t.Helper()
	gin.SetMode(gin.TestMode)
	w := httptest.NewRecorder()
	c, _ := gin.CreateTestContext(w)
	c.Request = httptest.NewRequest(http.MethodPost, "/x?"+query, strings.NewReader(body))
	if body != "" {
		c.Request.Header.Set("Content-Type", "application/json")
	}
	c.Params = gin.Params{{Key: "action", Value: action}}
	var req bindProbe
	return req, Bind(c, &req)
}

func TestBindMergesSourcesAndWordsErrorsLikeGoFrame(t *testing.T) {
	cases := []struct {
		action, query, body string
		key, err            string
	}{
		{"retry", "", `{"idempotency_key":"k1"}`, "k1", ""},
		{"retry", "idempotency_key=q", `{"idempotency_key":"b"}`, "b", ""},
		{"retry", "idempotency_key=q", `{}`, "q", ""},
		{"retry", "idempotency_key=q", `{broken`, "q", ""},
		{"explode", "", `{"idempotency_key":"k"}`, "", "The action value `explode` is not in acceptable range: retry,cancel,dismiss"},
		{"retry", "", `{}`, "", "The idempotency_key field is required"},
		{"retry", "", `{"idempotency_key":"日日日日日日"}`, "", "The idempotency_key value `日日日日日日` length must be equal or lesser than 5"},
		{"retry", "", `{"idempotency_key":"日日日日日"}`, "日日日日日", ""},
	}
	for _, tc := range cases {
		req, err := bindRequest(t, tc.action, tc.query, tc.body)
		got := ""
		if err != nil {
			got = err.Error()
		}
		if got != tc.err || (tc.err == "" && req.Key != tc.key) {
			t.Errorf("%s %q %q: key=%q err=%q, want key=%q err=%q", tc.action, tc.query, tc.body, req.Key, got, tc.key, tc.err)
		}
	}
}
