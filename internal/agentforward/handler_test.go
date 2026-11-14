package agentforward

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/config"
)

func TestAgentForwardTargetTranslatesRootURLToIngress(t *testing.T) {
	openAI := []byte(`{
		"model": "mojing-mirror",
		"stream": true,
		"messages": [{"role": "user", "content": "帮我看看今天皮肤状态"}],
		"custom": "{\"device_id\":\"dev-1\",\"user_id\":\"user-1\",\"forward_seq\":42,\"message_id\":\"msg-42\"}"
	}`)

	target, body, err := agentForwardTarget("http://127.0.0.1:8003", openAI, "trace-1", 1)
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if target != "http://127.0.0.1:8003/agent/ingress" {
		t.Fatalf("target = %q, want http://127.0.0.1:8003/agent/ingress", target)
	}
	var decoded map[string]any
	if err := json.Unmarshal(body, &decoded); err != nil {
		t.Fatalf("invalid json: %v", err)
	}
	if decoded["session_key"] != "main:dev-1" || decoded["tenant_key"] != "user-1" {
		t.Fatalf("unexpected identity fields: %+v", decoded)
	}
	if decoded["message_id"] != "msg-42" {
		t.Fatalf("expected message_id preserved, got %+v", decoded)
	}
	meta, _ := decoded["metadata"].(map[string]any)
	if meta["forward_seq"] != float64(42) {
		t.Fatalf("expected forward_seq=42, got %+v", meta)
	}
}

func TestAgentForwardReturnsJSONContentTypeOnUpstreamError(t *testing.T) {
	gin.SetMode(gin.TestMode)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		http.Error(w, "upstream down", http.StatusServiceUnavailable)
	}))
	defer srv.Close()

	h := New(config.Config{AgentBaseURL: srv.URL})
	engine := gin.New()
	h.Register(engine, "/agent/forward")

	req := httptest.NewRequest(http.MethodPost, "/agent/forward", strings.NewReader(`{"messages":[{"role":"user","content":"hi"}]}`))
	req.Header.Set("Content-Type", "application/json")
	rec := httptest.NewRecorder()
	engine.ServeHTTP(rec, req)

	if rec.Code != http.StatusBadGateway {
		t.Fatalf("status = %d, want 502; body=%s", rec.Code, rec.Body.String())
	}
	if ct := rec.Header().Get("Content-Type"); !strings.Contains(ct, "application/json") {
		t.Fatalf("Content-Type = %q, want application/json", ct)
	}
}
