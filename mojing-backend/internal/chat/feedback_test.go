package chat

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/auth"
)

func TestSubmitMessageFeedback(t *testing.T) {
	gin.SetMode(gin.TestMode)

	tests := []struct {
		name           string
		userID         string
		body           string
		agentStatus    int
		wantHTTPStatus int
		wantTraceID    string
		wantRating     string
	}{
		{
			name:           "unauthenticated returns 401",
			userID:         "",
			body:           `{"rating":"down","trace_id":"tr_1"}`,
			agentStatus:    http.StatusOK,
			wantHTTPStatus: http.StatusUnauthorized,
		},
		{
			name:           "invalid rating returns 400",
			userID:         "user-1",
			body:           `{"rating":"meh","trace_id":"tr_1"}`,
			agentStatus:    http.StatusOK,
			wantHTTPStatus: http.StatusBadRequest,
		},
		{
			name:           "valid contract mode forwards to agent feedback",
			userID:         "user-1",
			body:           `{"rating":"down","trace_id":"tr_fb_1","comment":"太慢"}`,
			agentStatus:    http.StatusOK,
			wantHTTPStatus: http.StatusOK,
			wantTraceID:    "tr_fb_1",
			wantRating:     "down",
		},
		{
			name:           "downstream agent 502 propagates error honestly",
			userID:         "user-1",
			body:           `{"rating":"up","trace_id":"tr_fb_2"}`,
			agentStatus:    http.StatusBadGateway,
			wantHTTPStatus: http.StatusBadGateway,
		},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			var captured map[string]any
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/agent/feedback" {
					t.Fatalf("unexpected path: %s", r.URL.Path)
				}
				if got := r.Header.Get("X-Mojing-Internal-Token"); got != "gw-tok" {
					t.Fatalf("missing internal token, got %q", got)
				}
				_ = json.NewDecoder(r.Body).Decode(&captured)
				w.WriteHeader(tc.agentStatus)
				_, _ = w.Write([]byte(`{"ok":true}`))
			}))
			defer srv.Close()

			ingress := agent.NewIngressClient(srv.URL, 0).WithInternalToken("gw-tok")
			h := New(nil, nil, nil, ingress, nil, nil)

			r := gin.New()
			g := r.Group("/api/mojing")
			g.Use(func(c *gin.Context) {
				if tc.userID == "" {
					c.AbortWithStatusJSON(http.StatusUnauthorized, gin.H{"code": 401})
					return
				}
				c.Set("auth.user", auth.User{UserID: tc.userID, Platform: "miniprogram"})
				c.Next()
			})
			h.Register(g)

			req := httptest.NewRequest(
				http.MethodPost,
				"/api/mojing/chat/sessions/sess_1/messages/msg_1/feedback",
				bytes.NewBufferString(tc.body),
			)
			req.Header.Set("Content-Type", "application/json")
			rec := httptest.NewRecorder()
			r.ServeHTTP(rec, req)

			if rec.Code != tc.wantHTTPStatus {
				t.Fatalf("status = %d, want %d; body=%s", rec.Code, tc.wantHTTPStatus, rec.Body.String())
			}
			if tc.wantHTTPStatus == http.StatusOK {
				if captured["trace_id"] != tc.wantTraceID {
					t.Fatalf("forwarded trace_id = %v, want %s", captured["trace_id"], tc.wantTraceID)
				}
				if captured["rating"] != tc.wantRating {
					t.Fatalf("forwarded rating = %v, want %s", captured["rating"], tc.wantRating)
				}
			}
		})
	}
}
