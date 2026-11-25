package tasks

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"
)

func TestInternalAgentTaskProgressRouteValidation(t *testing.T) {
	gin.SetMode(gin.TestMode)
	svc := New(nil, nil, nil, nil, nil)
	engine := gin.New()
	svc.RegisterAgent(engine.Group("/internal/agent"))

	// Empty / invalid progress_percent (< 0) must return 400
	req := httptest.NewRequest(http.MethodPost, "/internal/agent/tasks/task-1/progress", bytes.NewBufferString(`{"status":"progress","stage":"deep_content","progress_percent":-5}`))
	req.Header.Set("Content-Type", "application/json")
	w := httptest.NewRecorder()
	engine.ServeHTTP(w, req)
	if w.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for negative progress_percent, got %d (%s)", w.Code, w.Body.String())
	}

	// Missing db pool on valid request must return 503/500 instead of silent 200
	req2 := httptest.NewRequest(http.MethodPost, "/internal/agent/tasks/task-1/progress", bytes.NewBufferString(`{"status":"progress","stage":"deep_content","progress_percent":55}`))
	req2.Header.Set("Content-Type", "application/json")
	w2 := httptest.NewRecorder()
	engine.ServeHTTP(w2, req2)
	if w2.Code == http.StatusOK || w2.Code == http.StatusNotFound {
		t.Fatalf("expected error status when db is nil, got %d (%s)", w2.Code, w2.Body.String())
	}
}
