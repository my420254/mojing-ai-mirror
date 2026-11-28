package realtime_test

import (
	"io"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/config"
	"mojing-backend/internal/realtime"
)

func TestWebSocketProxySetsUpstreamHost(t *testing.T) {
	gin.SetMode(gin.TestMode)
	var gotHost, gotPath string
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotHost = r.Host
		gotPath = r.URL.Path
		w.WriteHeader(http.StatusOK)
		_, _ = io.WriteString(w, "ok")
	}))
	defer upstream.Close()

	engine := gin.New()
	realtime.RegisterWebSocketProxy(engine, config.Centrifuge{APIURL: upstream.URL + "/api"})
	gateway := httptest.NewServer(engine)
	defer gateway.Close()

	resp, err := http.Get(gateway.URL + "/connection/websocket")
	if err != nil {
		t.Fatalf("get proxy: %v", err)
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status = %d, want 200", resp.StatusCode)
	}
	wantHost := upstream.Listener.Addr().String()
	if gotHost != wantHost {
		t.Fatalf("upstream Host = %q, want %q", gotHost, wantHost)
	}
	if gotPath != "/connection/websocket" {
		t.Fatalf("upstream Path = %q, want /connection/websocket", gotPath)
	}
}
