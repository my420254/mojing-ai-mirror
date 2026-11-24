package personaldocs_test

import (
	"bytes"
	"encoding/json"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/personaldocs"
)

func setupRouter(agentURL string, userID string) *gin.Engine {
	gin.SetMode(gin.TestMode)
	r := gin.New()
	r.Use(func(c *gin.Context) {
		c.Set("auth.user", auth.User{
			TokenID:  "tok-1",
			UserID:   userID,
			Platform: "miniprogram",
		})
		c.Next()
	})
	api := r.Group("/api/mojing")
	personaldocs.New(agentURL).Register(api)
	return r
}

func TestPersonalDocsProxyListUploadStatusDelete(t *testing.T) {
	const expectedUser = "a5a25557-7750-4b20-91cf-cb20f4c621b3"
	var seenTenant string

	agentSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seenTenant = r.Header.Get("X-Tenant-Key")
		w.Header().Set("Content-Type", "application/json")
		switch {
		case r.Method == http.MethodGet && r.URL.Path == "/agent/personal-docs":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"tenant_key": seenTenant,
				"documents": []map[string]any{
					{"doc_id": "doc_123", "doc_name": "面部化妆品过敏原斑贴试验报告单.pdf", "chunk_count": 3},
				},
			})
		case r.Method == http.MethodPost && r.URL.Path == "/agent/personal-docs/upload":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"doc_id":   "doc_123",
				"doc_name": "report.md",
				"status":   "queued",
			})
		case r.Method == http.MethodGet && r.URL.Path == "/agent/personal-docs/doc_123/status":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"doc_id": "doc_123",
				"status": "ready",
				"chunks": 4,
			})
		case r.Method == http.MethodDelete && r.URL.Path == "/agent/personal-docs/doc_123":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"doc_id":         "doc_123",
				"deleted_chunks": 4,
			})
		default:
			w.WriteHeader(http.StatusNotFound)
			_ = json.NewEncoder(w).Encode(map[string]any{"detail": "DOC_NOT_FOUND"})
		}
	}))
	defer agentSrv.Close()

	router := setupRouter(agentSrv.URL, expectedUser)

	// 1. GET /api/mojing/personal-docs
	req := httptest.NewRequest(http.MethodGet, "/api/mojing/personal-docs", nil)
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK || seenTenant != expectedUser {
		t.Fatalf("list status=%d tenant=%s body=%s", rec.Code, seenTenant, rec.Body.String())
	}

	// 2. POST /api/mojing/personal-docs/upload (reject non-multipart)
	badReq := httptest.NewRequest(http.MethodPost, "/api/mojing/personal-docs/upload", bytes.NewBufferString("{}"))
	badReq.Header.Set("Content-Type", "application/json")
	badRec := httptest.NewRecorder()
	router.ServeHTTP(badRec, badReq)
	var badEnv map[string]any
	_ = json.Unmarshal(badRec.Body.Bytes(), &badEnv)
	if badEnv["code"] == float64(0) {
		t.Fatalf("expected non-zero business code for non-multipart upload: %s", badRec.Body.String())
	}

	// 3. POST /api/mojing/personal-docs/upload (valid multipart)
	var buf bytes.Buffer
	mw := multipart.NewWriter(&buf)
	fw, _ := mw.CreateFormFile("file", "report.md")
	_, _ = fw.Write([]byte("# 面部皮肤检测报告\n"))
	_ = mw.Close()
	upReq := httptest.NewRequest(http.MethodPost, "/api/mojing/personal-docs/upload", &buf)
	upReq.Header.Set("Content-Type", mw.FormDataContentType())
	upRec := httptest.NewRecorder()
	router.ServeHTTP(upRec, upReq)
	var upEnv map[string]any
	_ = json.Unmarshal(upRec.Body.Bytes(), &upEnv)
	if upEnv["code"] != float64(0) {
		t.Fatalf("upload failed: %s", upRec.Body.String())
	}

	// 4. GET /api/mojing/personal-docs/doc_123/status
	stReq := httptest.NewRequest(http.MethodGet, "/api/mojing/personal-docs/doc_123/status", nil)
	stRec := httptest.NewRecorder()
	router.ServeHTTP(stRec, stReq)
	var stEnv map[string]any
	_ = json.Unmarshal(stRec.Body.Bytes(), &stEnv)
	if stEnv["code"] != float64(0) {
		t.Fatalf("status failed: %s", stRec.Body.String())
	}

	// 5. DELETE /api/mojing/personal-docs/doc_123
	delReq := httptest.NewRequest(http.MethodDelete, "/api/mojing/personal-docs/doc_123", nil)
	delRec := httptest.NewRecorder()
	router.ServeHTTP(delRec, delReq)
	var delEnv map[string]any
	_ = json.Unmarshal(delRec.Body.Bytes(), &delEnv)
	if delEnv["code"] != float64(0) {
		t.Fatalf("delete failed: %s", delRec.Body.String())
	}
}
