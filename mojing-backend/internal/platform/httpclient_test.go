package platform

import (
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

// TestSharedHTTPClientStripsEnvProxy 固化不变量 I1：
// 即使宿主机环境变量注入了失效的 HTTP_PROXY / HTTPS_PROXY / ALL_PROXY，
// SharedTransport、NewHTTPClient 与 NewRestyClient 也必须直连目标而不被代理劫持。
func TestSharedHTTPClientStripsEnvProxy(t *testing.T) {
	if SharedTransport().Proxy != nil {
		t.Fatalf("invariant I1 violated: SharedTransport().Proxy must be nil")
	}

	t.Setenv("HTTP_PROXY", "http://127.0.0.1:1")
	t.Setenv("HTTPS_PROXY", "http://127.0.0.1:1")
	t.Setenv("ALL_PROXY", "http://127.0.0.1:1")
	t.Setenv("NO_PROXY", "")

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok"))
	}))
	defer srv.Close()

	resp, err := NewHTTPClient(2 * time.Second).Get(srv.URL)
	if err != nil {
		t.Fatalf("NewHTTPClient failed under poisoned proxy env: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200, got %d", resp.StatusCode)
	}

	rresp, err := NewRestyClient(srv.URL, 2*time.Second).R().Get("/")
	if err != nil {
		t.Fatalf("NewRestyClient failed under poisoned proxy env: %v", err)
	}
	if rresp.StatusCode() != http.StatusOK {
		t.Fatalf("expected 200 from resty, got %d", rresp.StatusCode())
	}
}
