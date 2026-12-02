package agentforward

import (
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
)

type stubForwardGuard struct {
	validToken string
	deviceID   string
	deviceCode string
	owner      string
	binding    string
}

func (s stubForwardGuard) AuthenticateForwardDevice(
	_ context.Context,
	authHeader, _, claimedDeviceID, claimedDeviceCode string,
) (*DeviceIdentity, error) {
	tok := httpx.BearerToken(authHeader)
	if tok == "" {
		return nil, httpx.NotAuthorized("DEVICE_TOKEN_REQUIRED")
	}
	if tok != s.validToken {
		return nil, httpx.NotAuthorized("DEVICE_TOKEN_INVALID")
	}
	if claimedDeviceID != "" && claimedDeviceID != s.deviceID {
		return nil, httpx.NotAuthorized("DEVICE_AUTH_DEVICE_MISMATCH")
	}
	if claimedDeviceCode != "" && s.deviceCode != "" && claimedDeviceCode != s.deviceCode {
		return nil, httpx.NotAuthorized("DEVICE_AUTH_DEVICE_MISMATCH")
	}
	return &DeviceIdentity{DeviceID: s.deviceID, DeviceCode: s.deviceCode}, nil
}

func (s stubForwardGuard) ActiveDeviceBinding(_ context.Context, deviceID string) (string, string, error) {
	if deviceID != s.deviceID {
		return "", "", nil
	}
	return s.owner, s.binding, nil
}

func TestAgentForwardRequiresDeviceAuthInjectsAuthoritativeOwnerAndGuardsAbort(t *testing.T) {
	gin.SetMode(gin.TestMode)
	var upstreamHits atomic.Int32
	var seenAuth, seenInternalTok, seenTrace, seenTenantHdr string
	var seenIngressBody, seenAbortBody map[string]any

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		upstreamHits.Add(1)
		seenAuth = r.Header.Get("Authorization")
		seenInternalTok = r.Header.Get("X-Mojing-Internal-Token")
		seenTrace = r.Header.Get("X-Trace-Id")
		seenTenantHdr = r.Header.Get("X-Tenant-Key")

		if strings.HasSuffix(r.URL.Path, "/abort") {
			var body map[string]any
			if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
				t.Errorf("decode abort body: %v", err)
			}
			seenAbortBody = body
			w.Header().Set("Content-Type", "application/json")
			if _, err := w.Write([]byte(`{"code":0,"ok":true}`)); err != nil {
				t.Errorf("write abort response: %v", err)
			}
			return
		}

		var body map[string]any
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Errorf("decode ingress body: %v", err)
		}
		seenIngressBody = body
		w.Header().Set("Content-Type", "text/event-stream")
		if _, err := w.Write([]byte("data: [DONE]\n\n")); err != nil {
			t.Errorf("write sse response: %v", err)
		}
	}))
	defer srv.Close()

	cfg := config.Config{AgentBaseURL: srv.URL}
	cfg.Auth.AgentProjectionToken = "gw-secret-02"

	guard := stubForwardGuard{
		validToken: "dev_real_token_01",
		deviceID:   "dev-1",
		deviceCode: "MJDEV001",
		owner:      "user-b",
		binding:    "bind-b",
	}
	h := New(cfg).WithDeviceGuard(guard)
	engine := gin.New()
	engine.Use(httpx.Trace(slog.Default()))
	h.Register(engine, "/agent/forward/v1/chat/completions")

	// 1) Unauthenticated caller (even with empty user_id trying to spoof bound device) MUST get 401 with 0 upstream calls
	unauthReq := httptest.NewRequest(
		http.MethodPost,
		"/agent/forward/v1/chat/completions",
		strings.NewReader(`{"messages":[{"role":"user","content":"偷看护肤柜"}],"custom":"{\"device_id\":\"dev-1\"}"}`),
	)
	unauthReq.Header.Set("Content-Type", "application/json")
	unauthRec := httptest.NewRecorder()
	engine.ServeHTTP(unauthRec, unauthReq)
	if unauthRec.Code != http.StatusUnauthorized {
		t.Fatalf("unauthenticated forward status = %d, want 401; body=%s", unauthRec.Code, unauthRec.Body.String())
	}
	if upstreamHits.Load() != 0 {
		t.Fatalf("expected 0 upstream calls on unauthenticated forward, got %d", upstreamHits.Load())
	}

	// 2) Device token for dev-1 claiming device_id=dev-2 MUST get 401 with 0 upstream calls
	mismatchReq := httptest.NewRequest(
		http.MethodPost,
		"/agent/forward/v1/chat/completions",
		strings.NewReader(`{"messages":[{"role":"user","content":"越权"}],"custom":"{\"device_id\":\"dev-2\"}"}`),
	)
	mismatchReq.Header.Set("Content-Type", "application/json")
	mismatchReq.Header.Set("Authorization", "Bearer dev_real_token_01")
	mismatchRec := httptest.NewRecorder()
	engine.ServeHTTP(mismatchRec, mismatchReq)
	if mismatchRec.Code != http.StatusUnauthorized {
		t.Fatalf("cross-device forward status = %d, want 401; body=%s", mismatchRec.Code, mismatchRec.Body.String())
	}

	// 3) Stale owner user-a with valid device token MUST be rejected 409 in <= 50ms with 0 upstream calls
	t0 := time.Now()
	staleReq := httptest.NewRequest(
		http.MethodPost,
		"/agent/forward/v1/chat/completions",
		strings.NewReader(`{"messages":[{"role":"user","content":"看我护肤柜"}],"custom":"{\"device_id\":\"dev-1\",\"user_id\":\"user-a\",\"binding_id\":\"bind-a\"}"}`),
	)
	staleReq.Header.Set("Content-Type", "application/json")
	staleReq.Header.Set("Authorization", "Bearer dev_real_token_01")
	staleReq.Header.Set("X-Trace-Id", "trace-stale-01")
	staleRec := httptest.NewRecorder()
	engine.ServeHTTP(staleRec, staleReq)
	if staleRec.Code != http.StatusConflict {
		t.Fatalf("stale ownership status = %d, want 409; body=%s", staleRec.Code, staleRec.Body.String())
	}
	if elapsed := time.Since(t0); elapsed > 50*time.Millisecond {
		t.Fatalf("stale rejection took %v (> 50ms)", elapsed)
	}
	if upstreamHits.Load() != 0 {
		t.Fatalf("expected 0 upstream calls on stale ownership, got %d", upstreamHits.Load())
	}

	// 4) Valid device token with OMITTED user_id/binding_id: server MUST inject authoritative owner user-b & bind-b
	okReq := httptest.NewRequest(
		http.MethodPost,
		"/agent/forward/v1/chat/completions",
		strings.NewReader(`{"messages":[{"role":"user","content":"你好"}],"custom":"{\"device_id\":\"dev-1\"}"}`),
	)
	okReq.Header.Set("Content-Type", "application/json")
	okReq.Header.Set("Authorization", "Bearer dev_real_token_01")
	okReq.Header.Set("X-Trace-Id", "trace-g-data-03-fwd")
	okReq.Header.Set("X-Mojing-Internal-Token", "spoofed-attacker-token")
	okRec := httptest.NewRecorder()
	engine.ServeHTTP(okRec, okReq)
	if okRec.Code != http.StatusOK {
		t.Fatalf("valid forward status = %d, want 200; body=%s", okRec.Code, okRec.Body.String())
	}
	if seenInternalTok != "gw-secret-02" || seenAuth != "Bearer gw-secret-02" {
		t.Fatalf("unexpected upstream auth headers: internal=%q auth=%q", seenInternalTok, seenAuth)
	}
	echoedFwdTrace := okRec.Header().Get("X-Trace-Id")
	if seenTrace == "trace-g-data-03-fwd" || len(seenTrace) != 36 || seenTrace[14] != '7' || seenTrace != echoedFwdTrace {
		t.Fatalf("upstream X-Trace-Id = %q echoed = %q (want gateway-minted UUIDv7)", seenTrace, echoedFwdTrace)
	}
	if seenTenantHdr != "user-b" {
		t.Fatalf("upstream X-Tenant-Key = %q, want user-b", seenTenantHdr)
	}
	if seenIngressBody["tenant_key"] != "user-b" ||
		seenIngressBody["user_id"] != "user-b" ||
		seenIngressBody["owner_user_id"] != "user-b" ||
		seenIngressBody["binding_id"] != "bind-b" ||
		seenIngressBody["session_id"] != "main:dev-1" {
		t.Fatalf("expected authoritative owner/binding/session injected, got %+v", seenIngressBody)
	}

	// 5) Unauthenticated /abort MUST get 401
	unauthAbort := httptest.NewRequest(http.MethodPost, "/agent/forward/agent/sessions/main:dev-1/abort", strings.NewReader(`{}`))
	unauthAbortRec := httptest.NewRecorder()
	engine.ServeHTTP(unauthAbortRec, unauthAbort)
	if unauthAbortRec.Code != http.StatusUnauthorized {
		t.Fatalf("unauth abort status = %d, want 401; body=%s", unauthAbortRec.Code, unauthAbortRec.Body.String())
	}

	// 6) Authenticated dev-1 trying to abort main:dev-other MUST get 403
	crossAbort := httptest.NewRequest(http.MethodPost, "/agent/forward/agent/sessions/main:dev-other/abort", strings.NewReader(`{}`))
	crossAbort.Header.Set("Authorization", "Bearer dev_real_token_01")
	crossAbortRec := httptest.NewRecorder()
	engine.ServeHTTP(crossAbortRec, crossAbort)
	if crossAbortRec.Code != http.StatusForbidden {
		t.Fatalf("cross-device abort status = %d, want 403; body=%s", crossAbortRec.Code, crossAbortRec.Body.String())
	}

	// 7) Authenticated dev-1 aborting main:dev-1 succeeds with authoritative tenant_key=user-b and X-Trace-Id
	abortReq := httptest.NewRequest(http.MethodPost, "/agent/forward/agent/sessions/main:dev-1/abort", strings.NewReader(`{}`))
	abortReq.Header.Set("Authorization", "Bearer dev_real_token_01")
	abortReq.Header.Set("X-Trace-Id", "trace-abort-01")
	abortRec := httptest.NewRecorder()
	engine.ServeHTTP(abortRec, abortReq)
	if abortRec.Code != http.StatusOK {
		t.Fatalf("abort forward status = %d, want 200; body=%s", abortRec.Code, abortRec.Body.String())
	}
	echoedAbortTrace := abortRec.Header().Get("X-Trace-Id")
	if seenTrace == "trace-abort-01" || len(seenTrace) != 36 || seenTrace[14] != '7' || seenTrace != echoedAbortTrace || seenInternalTok != "gw-secret-02" || seenTenantHdr != "user-b" {
		t.Fatalf("abort headers mismatch: trace=%q echoed=%q internal=%q tenant=%q", seenTrace, echoedAbortTrace, seenInternalTok, seenTenantHdr)
	}
	if seenAbortBody["tenant_key"] != "user-b" {
		t.Fatalf("abort body tenant_key = %v, want user-b", seenAbortBody["tenant_key"])
	}
}
