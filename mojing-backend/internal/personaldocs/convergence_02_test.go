package personaldocs_test

import (
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/personaldocs"
)

func TestPersonalDocsForwardsInternalTokenAndTraceID(t *testing.T) {
	var seenTrace, seenInternalTok, seenAuth string
	agentSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seenTrace = r.Header.Get("X-Trace-Id")
		seenInternalTok = r.Header.Get("X-Mojing-Internal-Token")
		seenAuth = r.Header.Get("Authorization")
		w.Header().Set("Content-Type", "application/json")
		if err := json.NewEncoder(w).Encode(map[string]any{"docs": []any{}}); err != nil {
			t.Errorf("encode personal-docs response: %v", err)
		}
	}))
	defer agentSrv.Close()

	gin.SetMode(gin.TestMode)
	r := gin.New()
	r.Use(httpx.Trace(slog.Default()))
	r.Use(func(c *gin.Context) {
		c.Set("auth.user", auth.User{TokenID: "t1", UserID: "u-pd-1", Platform: "miniprogram"})
		c.Next()
	})
	api := r.Group("/api/mojing")
	personaldocs.New(agentSrv.URL).WithInternalToken("pd-secret-02").Register(api)

	req := httptest.NewRequest(http.MethodGet, "/api/mojing/personal-docs", nil)
	req.Header.Set("X-Trace-Id", "trace-g-data-03-pd")
	rec := httptest.NewRecorder()
	r.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d body = %s", rec.Code, rec.Body.String())
	}
	echoedTrace := rec.Header().Get("X-Trace-Id")
	if seenTrace == "trace-g-data-03-pd" || len(seenTrace) != 36 || seenTrace[14] != '7' || seenTrace != echoedTrace {
		t.Fatalf("X-Trace-Id = %q echoed = %q, want gateway-minted UUIDv7", seenTrace, echoedTrace)
	}
	if seenInternalTok != "pd-secret-02" || seenAuth != "Bearer pd-secret-02" {
		t.Fatalf("internal auth headers missing: internal=%q auth=%q", seenInternalTok, seenAuth)
	}
}
