// Package personaldocs proxies authenticated MiniProgram personal skin document
// management (/api/mojing/personal-docs/*) to mojing_agent (/agent/personal-docs/*)
// with X-Tenant-Key bound strictly to the authenticated user's UUID.
package personaldocs

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

// Handler proxies personal facial RAG document requests to mojing_agent.
type Handler struct {
	agentBaseURL  string
	internalToken string
	client        *http.Client
}

// New creates a personaldocs Handler targeting agentBaseURL.
func New(agentBaseURL string) *Handler {
	return &Handler{
		agentBaseURL: strings.TrimRight(strings.TrimSpace(agentBaseURL), "/"),
		client:       platform.NewHTTPClient(35 * time.Second),
	}
}

// WithInternalToken configures the shared gateway token for authenticating with mojing_agent.
func (h *Handler) WithInternalToken(token string) *Handler {
	h.internalToken = strings.TrimSpace(token)
	return h
}

// Register mounts personal-docs endpoints on the authenticated /api/mojing group.
func (h *Handler) Register(r gin.IRoutes) {
	r.GET("/personal-docs", h.List)
	r.POST("/personal-docs/upload", h.Upload)
	r.GET("/personal-docs/:doc_id/status", h.Status)
	r.DELETE("/personal-docs/:doc_id", h.Delete)
}

// List returns the authenticated user's personal RAG documents (both uploaded and auto-archived external reports).
func (h *Handler) List(c *gin.Context) {
	user := auth.Current(c)
	data, err := h.forwardJSON(c.Request.Context(), http.MethodGet, "/agent/personal-docs", user.UserID, nil, "")
	httpx.AppJSON(c, data, err)
}

// Upload streams a multipart/form-data file upload (.pdf/.docx/.md/.txt/.jpg/.png) to mojing_agent.
func (h *Handler) Upload(c *gin.Context) {
	user := auth.Current(c)
	contentType := c.GetHeader("Content-Type")
	if !strings.HasPrefix(strings.ToLower(contentType), "multipart/form-data") {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("CONTENT_TYPE_MULTIPART_REQUIRED"))
		return
	}
	ctx, cancel := context.WithTimeout(c.Request.Context(), 35*time.Second)
	defer cancel()
	data, err := h.forwardJSON(ctx, http.MethodPost, "/agent/personal-docs/upload", user.UserID, c.Request.Body, contentType)
	httpx.AppJSON(c, data, err)
}

// Status queries background ingestion status for a specific personal document.
func (h *Handler) Status(c *gin.Context) {
	user := auth.Current(c)
	docID := strings.TrimSpace(c.Param("doc_id"))
	if docID == "" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("DOC_ID_REQUIRED"))
		return
	}
	path := fmt.Sprintf("/agent/personal-docs/%s/status", url.PathEscape(docID))
	data, err := h.forwardJSON(c.Request.Context(), http.MethodGet, path, user.UserID, nil, "")
	httpx.AppJSON(c, data, err)
}

// Delete removes a document and all its vector/BM25 chunks from the user's personal RAG store.
func (h *Handler) Delete(c *gin.Context) {
	user := auth.Current(c)
	docID := strings.TrimSpace(c.Param("doc_id"))
	if docID == "" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("DOC_ID_REQUIRED"))
		return
	}
	path := fmt.Sprintf("/agent/personal-docs/%s", url.PathEscape(docID))
	data, err := h.forwardJSON(c.Request.Context(), http.MethodDelete, path, user.UserID, nil, "")
	httpx.AppJSON(c, data, err)
}

func (h *Handler) forwardJSON(
	ctx context.Context,
	method string,
	path string,
	tenantKey string,
	body io.Reader,
	contentType string,
) (map[string]any, error) {
	if h.agentBaseURL == "" {
		return nil, httpx.Unavailable("AGENT_BASE_URL_UNCONFIGURED")
	}
	req, err := http.NewRequestWithContext(ctx, method, h.agentBaseURL+path, body)
	if err != nil {
		return nil, httpx.Internal("PERSONAL_DOCS_REQUEST_BUILD_FAILED")
	}
	req.Header.Set("X-Tenant-Key", tenantKey)
	if h.internalToken != "" {
		req.Header.Set("X-Mojing-Internal-Token", h.internalToken)
		req.Header.Set("Authorization", "Bearer "+h.internalToken)
	}
	if tid := strings.TrimSpace(platform.TraceID(ctx)); tid != "" {
		req.Header.Set("X-Trace-Id", tid)
		if tp := agent.FormatTraceparent(tid); tp != "" {
			req.Header.Set("traceparent", tp)
		}
	}
	if contentType != "" {
		req.Header.Set("Content-Type", contentType)
	}
	resp, err := h.client.Do(req)
	if err != nil {
		return nil, httpx.Unavailable("PERSONAL_DOCS_UPSTREAM_UNAVAILABLE")
	}
	defer resp.Body.Close()

	raw, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if err != nil {
		return nil, httpx.Internal("PERSONAL_DOCS_READ_FAILED")
	}
	var parsed map[string]any
	if len(raw) > 0 {
		if err := json.Unmarshal(raw, &parsed); err != nil && resp.StatusCode < 400 {
			return nil, httpx.Internal("PERSONAL_DOCS_DECODE_FAILED")
		}
	}
	if resp.StatusCode >= 400 {
		detail := "PERSONAL_DOCS_REQUEST_FAILED"
		if parsed != nil {
			if d, ok := parsed["detail"].(string); ok && strings.TrimSpace(d) != "" {
				detail = strings.TrimSpace(d)
			}
		}
		if resp.StatusCode == http.StatusNotFound {
			return nil, httpx.NotFound(detail)
		}
		if resp.StatusCode >= 500 {
			return nil, httpx.Internal(detail)
		}
		return nil, httpx.InvalidParameter(detail)
	}
	if parsed == nil {
		parsed = map[string]any{"ok": true}
	}
	return parsed, nil
}
