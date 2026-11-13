package realtime

import (
	"net/http"
	"net/http/httputil"
	"net/url"
	"strings"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/config"
)

// RegisterWebSocketProxy mounts /connection/websocket → Centrifugo when apiUrl is set.
func RegisterWebSocketProxy(engine *gin.Engine, cfg config.Centrifuge) {
	raw := strings.TrimSpace(cfg.APIURL)
	if raw == "" {
		engine.Any("/connection/websocket", func(c *gin.Context) {
			c.String(http.StatusBadGateway, "realtime service unavailable")
		})
		return
	}
	upstream, err := url.Parse(strings.TrimSuffix(raw, "/api"))
	if err != nil || upstream.Scheme == "" || upstream.Host == "" {
		engine.Any("/connection/websocket", func(c *gin.Context) {
			c.String(http.StatusBadGateway, "realtime service unavailable")
		})
		return
	}
	proxy := httputil.NewSingleHostReverseProxy(upstream)
	proxy.FlushInterval = -1
	proxy.ErrorHandler = func(w http.ResponseWriter, _ *http.Request, _ error) {
		http.Error(w, "realtime service unavailable", http.StatusBadGateway)
	}
	engine.Any("/connection/websocket", func(c *gin.Context) {
		proxy.ServeHTTP(c.Writer, c.Request)
	})
}
