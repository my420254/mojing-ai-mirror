package httpx

import (
	"bytes"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/gin-gonic/gin"
	"mojing-backend/internal/platform"
)

func newTestEngine(token string) (*gin.Engine, *bool) {
	gin.SetMode(gin.TestMode)
	called := false
	engine := gin.New()
	engine.Use(Trace(slog.New(slog.NewTextHandler(io.Discard, nil))), gin.Recovery())
	engine.POST("/internal/agent/x", AgentProjection(token, AgentJSON), func(c *gin.Context) {
		called = true
		AgentJSON(c, gin.H{"ok": true}, nil)
	})
	engine.GET("/api/mojing/ping", func(c *gin.Context) {
		JSON(c, gin.H{"ok": true}, nil)
	})
	engine.GET("/panic", func(*gin.Context) { panic("boom") })
	return engine, &called
}

func TestAgentProjection(t *testing.T) {
	cases := []struct {
		name, token, header, wantBody string
		wantCalled                    bool
	}{
		{"unconfigured", "", "Bearer x", "AGENT_MESSAGE_AUTH_UNCONFIGURED", false},
		{"missing header", "s3cret", "", "AGENT_MESSAGE_AUTH_INVALID", false},
		{"no bearer scheme", "s3cret", "s3cret", "AGENT_MESSAGE_AUTH_INVALID", false},
		{"wrong token", "s3cret", "Bearer nope", "AGENT_MESSAGE_AUTH_INVALID", false},
		{"lowercase scheme", "s3cret", "bearer s3cret", `"code":0`, true},
		{"match", "s3cret", "Bearer s3cret", `"code":0`, true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			engine, called := newTestEngine(tc.token)
			req := httptest.NewRequest(http.MethodPost, "/internal/agent/x", nil)
			if tc.header != "" {
				req.Header.Set("Authorization", tc.header)
			}
			rec := httptest.NewRecorder()
			engine.ServeHTTP(rec, req)
			if *called != tc.wantCalled {
				t.Fatalf("handler called = %v", *called)
			}
			if !strings.Contains(rec.Body.String(), tc.wantBody) {
				t.Fatalf("body = %s", rec.Body.String())
			}
		})
	}
}

func TestTraceIDEchoedAndGenerated(t *testing.T) {
	engine, _ := newTestEngine("s3cret")

	req := httptest.NewRequest(http.MethodPost, "/internal/agent/x", nil)
	req.Header.Set("Authorization", "Bearer s3cret")
	req.Header.Set("X-Trace-Id", "caller-trace")
	rec := httptest.NewRecorder()
	engine.ServeHTTP(rec, req)
	if rec.Header().Get("X-Trace-Id") != "caller-trace" || !strings.Contains(rec.Body.String(), "caller-trace") {
		t.Fatalf("trace not propagated: %v %s", rec.Header(), rec.Body.String())
	}

	req = httptest.NewRequest(http.MethodPost, "/internal/agent/x", nil)
	req.Header.Set("Authorization", "Bearer s3cret")
	rec = httptest.NewRecorder()
	engine.ServeHTTP(rec, req)
	if len(rec.Header().Get("X-Trace-Id")) != 36 {
		t.Fatalf("generated trace = %q", rec.Header().Get("X-Trace-Id"))
	}

	for _, hostile := range []string{strings.Repeat("a", 65), "x\"}\n{\"level\":\"ERROR", "a b"} {
		req = httptest.NewRequest(http.MethodPost, "/internal/agent/x", nil)
		req.Header.Set("Authorization", "Bearer s3cret")
		req.Header.Set("X-Trace-Id", hostile)
		rec = httptest.NewRecorder()
		engine.ServeHTTP(rec, req)
		if got := rec.Header().Get("X-Trace-Id"); got == hostile || len(got) != 36 {
			t.Fatalf("hostile trace %q reused as %q", hostile, got)
		}
	}
}

func TestPublicIngressAlwaysMintsFreshUUIDv7TraceID(t *testing.T) {
	engine, _ := newTestEngine("s3cret")

	req1 := httptest.NewRequest(http.MethodGet, "/api/mojing/ping", nil)
	req1.Header.Set("X-Trace-Id", "spoofed-duplicate-trace-001")
	rec1 := httptest.NewRecorder()
	engine.ServeHTTP(rec1, req1)

	req2 := httptest.NewRequest(http.MethodGet, "/api/mojing/ping", nil)
	req2.Header.Set("X-Trace-Id", "spoofed-duplicate-trace-001")
	rec2 := httptest.NewRecorder()
	engine.ServeHTTP(rec2, req2)

	t1 := rec1.Header().Get("X-Trace-Id")
	t2 := rec2.Header().Get("X-Trace-Id")
	if t1 == "spoofed-duplicate-trace-001" || t2 == "spoofed-duplicate-trace-001" {
		t.Fatalf("public ingress trusted client X-Trace-Id: t1=%q t2=%q", t1, t2)
	}
	if len(t1) != 36 || t1[14] != '7' || len(t2) != 36 || t2[14] != '7' {
		t.Fatalf("expected 36-char UUIDv7 traces, got t1=%q t2=%q", t1, t2)
	}
	if t1 == t2 {
		t.Fatalf("duplicate public UUIDv7 trace generated: %q", t1)
	}
	if got := platform.NewUUIDv7(); len(got) != 36 || got[14] != '7' {
		t.Fatalf("platform.NewUUIDv7() = %q, want RFC9562 v7 UUID", got)
	}
}

func TestRecoveryKeepsServing(t *testing.T) {
	engine, _ := newTestEngine("s3cret")
	rec := httptest.NewRecorder()
	engine.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/panic", nil))
	if rec.Code != http.StatusInternalServerError {
		t.Fatalf("status = %d", rec.Code)
	}
}

func TestJSONEnvelopeMatchesHotGo(t *testing.T) {
	gin.SetMode(gin.TestMode)
	var buf bytes.Buffer
	engine := gin.New()
	engine.Use(Trace(platform.NewLogger(&buf)))
	engine.GET("/fail", func(c *gin.Context) { JSON(c, nil, NotFound("DEVICE_NOT_FOUND")) })
	rec := httptest.NewRecorder()
	engine.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/fail", nil))
	if rec.Code != http.StatusBadRequest ||
		!strings.Contains(rec.Body.String(), `"code":"Not Found"`) ||
		!strings.Contains(rec.Body.String(), `"message":"DEVICE_NOT_FOUND"`) {
		t.Fatalf("envelope = %d %s", rec.Code, rec.Body.String())
	}
	if !strings.Contains(buf.String(), `"trace_id"`) {
		t.Fatalf("rejection log missing trace id: %s", buf.String())
	}
}

func TestDependencyFailureIsUnavailable(t *testing.T) {
	gin.SetMode(gin.TestMode)
	engine := gin.New()
	engine.GET("/health", func(c *gin.Context) { JSON(c, nil, Unavailable("POSTGRES_UNAVAILABLE")) })
	rec := httptest.NewRecorder()
	engine.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/health", nil))
	if rec.Code != http.StatusServiceUnavailable || !strings.Contains(rec.Body.String(), "POSTGRES_UNAVAILABLE") {
		t.Fatalf("health = %d %s", rec.Code, rec.Body.String())
	}

	// health(Deps{}) with nil DB and nil Redis must not panic and should report not_configured.
	nilEngine := gin.New()
	nilEngine.GET("/health", health(Deps{}))
	nilRec := httptest.NewRecorder()
	nilEngine.ServeHTTP(nilRec, httptest.NewRequest(http.MethodGet, "/health", nil))
	if nilRec.Code != http.StatusOK || !strings.Contains(nilRec.Body.String(), `"postgres":"not_configured"`) {
		t.Fatalf("nil deps health = %d %s", nilRec.Code, nilRec.Body.String())
	}
}

func TestIsLongLivedRequestExemptions(t *testing.T) {
	gin.SetMode(gin.TestMode)
	exemptPaths := []string{
		"/connection/websocket",
		"/agent/forward",
		"/agent/ingress",
		"/api/mojing/media/assets/upload",
		"/api/mojing/personal-docs/upload",
		"/api/mojing/skincare-cabinet/recognize",
		"/api/mojing/deep-reports/dr-123/regenerate",
		"/api/mojing/chat/sessions/s-1/send",
	}
	for _, p := range exemptPaths {
		rec := httptest.NewRecorder()
		c, _ := gin.CreateTestContext(rec)
		c.Request = httptest.NewRequest(http.MethodPost, p, nil)
		if !isLongLivedRequest(c) {
			t.Fatalf("expected %s to be exempt from short timeout", p)
		}
	}
	shortPaths := []string{
		"/api/mojing/skincare-cabinet/products",
		"/api/mojing/deep-reports/dr-123",
		"/api/mojing/chat/sessions/s-1/history",
	}
	for _, p := range shortPaths {
		rec := httptest.NewRecorder()
		c, _ := gin.CreateTestContext(rec)
		c.Request = httptest.NewRequest(http.MethodGet, p, nil)
		if isLongLivedRequest(c) {
			t.Fatalf("expected %s NOT to be exempt from short timeout", p)
		}
	}
}
