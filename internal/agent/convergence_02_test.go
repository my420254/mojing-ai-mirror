package agent_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/platform"
)

func TestIngressAndClientPropagateTraceIDAndInternalTokenAndWipe(t *testing.T) {
	const (
		secret  = "internal-secret-02"
		traceID = "trace-g-data-03-go-agent-client"
	)
	var seen []struct {
		Path   string
		Auth   string
		IntTok string
		Trace  string
		Body   map[string]any
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		if r.Body != nil {
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil && err.Error() != "EOF" {
				t.Errorf("decode request body (%s): %v", r.URL.Path, err)
			}
		}
		seen = append(seen, struct {
			Path   string
			Auth   string
			IntTok string
			Trace  string
			Body   map[string]any
		}{
			Path:   r.URL.Path,
			Auth:   r.Header.Get("Authorization"),
			IntTok: r.Header.Get("X-Mojing-Internal-Token"),
			Trace:  r.Header.Get("X-Trace-Id"),
			Body:   body,
		})
		writeResp := func(ct, payload string) {
			w.Header().Set("Content-Type", ct)
			if _, err := w.Write([]byte(payload)); err != nil {
				t.Errorf("write response (%s): %v", r.URL.Path, err)
			}
		}
		switch r.URL.Path {
		case "/agent/ingress":
			writeResp("text/event-stream", "data: {\"type\":\"chunk\",\"data\":{\"text\":\"ok\"}}\n\ndata: {\"type\":\"done\",\"data\":{}}\n\n")
		case "/agent/sessions/s-1/boundary":
			writeResp("application/json", `{"code":0,"ok":true}`)
		case "/internal/tasks/t-1/cancel":
			writeResp("application/json", `{"task_id":"t-1","status":"cancelled"}`)
		case "/internal/agent/journey/event":
			writeResp("application/json", `{"event":"skin_analysis_completed","stage_before":"novice","stage_after":"active","promoted":true}`)
		case "/internal/agent/privacy/wipe":
			writeResp("application/json", `{"ok":true,"tenant_key":"u-1"}`)
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	ctx := platform.WithTraceID(context.Background(), traceID)

	ing := agent.NewIngressClient(srv.URL, 5*time.Second).WithInternalToken(secret)
	if _, err := ing.RecordBoundary(ctx, agent.BoundaryReq{SessionID: "s-1", UserID: "u-1"}); err != nil {
		t.Fatalf("RecordBoundary failed: %v", err)
	}
	if _, err := ing.Stream(ctx, agent.IngressRequest{
		TenantKey: "u-1",
		SessionID: "s-1",
		Message:   "你好",
	}, func([]byte) error { return nil }); err != nil {
		t.Fatalf("Stream failed: %v", err)
	}

	cli := agent.NewClient(srv.URL, secret)
	if err := cli.Cancel(ctx, "u-1", "t-1", "idem-1"); err != nil {
		t.Fatalf("Cancel failed: %v", err)
	}
	if _, err := cli.RecordJourneyEvent(ctx, "u-1", "skin_analysis_completed"); err != nil {
		t.Fatalf("RecordJourneyEvent failed: %v", err)
	}
	if err := cli.WipeUserPrivacy(ctx, "u-1"); err != nil {
		t.Fatalf("WipeUserPrivacy failed: %v", err)
	}

	if len(seen) != 5 {
		t.Fatalf("expected 5 outbound calls, got %d", len(seen))
	}
	for i, call := range seen {
		if call.Auth != "Bearer "+secret {
			t.Fatalf("call[%d] %s Authorization = %q, want Bearer secret", i, call.Path, call.Auth)
		}
		if call.IntTok != secret {
			t.Fatalf("call[%d] %s X-Mojing-Internal-Token = %q, want secret", i, call.Path, call.IntTok)
		}
		if call.Trace != traceID {
			t.Fatalf("call[%d] %s X-Trace-Id = %q, want %q", i, call.Path, call.Trace, traceID)
		}
	}
}
