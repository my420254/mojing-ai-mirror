package realtime

import (
	"net/http"
	"net/http/httputil"
	"net/url"
	"strings"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/config"
	"mojing-backend/internal/platform"
)

// RegisterWebSocketProxy 将 /connection/websocket 路由挂载到 Gin 引擎并反向代理至 Centrifugo 服务。
// 参数：
//   - engine: 全局 Gin 根引擎（直接挂载在根路径，而非 /api/mojing，因为 WebSocket 握手自带 JWT，不走 HTTP Bearer 中间件）；
//   - cfg: Centrifugo 配置，使用其 APIURL 推导上游基础地址。
//
// 当 APIURL 为空或解析失败时，不中断服务启动，而是降级挂载返回 502 Bad Gateway 的占位路由，
// 确保核心 REST API 在实时网关未配置时依然可用。
func RegisterWebSocketProxy(engine *gin.Engine, cfg config.Centrifuge) {
	raw := strings.TrimSpace(cfg.APIURL)
	if raw == "" {
		engine.Any("/connection/websocket", func(c *gin.Context) {
			c.String(http.StatusBadGateway, "realtime service unavailable")
		})
		return
	}
	// APIURL 通常形如 "https://rt.example.com/api"，去掉尾部 "/api" 得到 Centrifugo 根 URL。
	upstream, err := url.Parse(strings.TrimSuffix(raw, "/api"))
	if err != nil || upstream.Scheme == "" || upstream.Host == "" {
		engine.Any("/connection/websocket", func(c *gin.Context) {
			c.String(http.StatusBadGateway, "realtime service unavailable")
		})
		return
	}
	// 基于标准库 httputil.NewSingleHostReverseProxy 构建反向代理，Go 标准库原生支持 Upgrade: websocket 透传。
	proxy := httputil.NewSingleHostReverseProxy(upstream)
	proxy.Transport = platform.SharedTransport()
	defaultDirector := proxy.Director
	proxy.Director = func(req *http.Request) {
		defaultDirector(req)
		// 必须重写 req.Host 为上游 Host：部分云上 TLS 负载均衡（如火山引擎 ALB）或虚拟主机网关
		// 依赖 HTTP Host 头进行后端路由和 SNI 校验，沿用客户端原始 Host 会导致 404/421。
		req.Host = upstream.Host
	}
	// FlushInterval = -1 表示立即刷新响应流，防止长连接/流式帧在代理缓冲区滞留导致高延迟。
	proxy.FlushInterval = -1
	// 屏蔽上游连接错误细节，统一返回简洁的 502 文本响应，避免泄露内网拓扑。
	proxy.ErrorHandler = func(w http.ResponseWriter, _ *http.Request, _ error) {
		http.Error(w, "realtime service unavailable", http.StatusBadGateway)
	}
	engine.Any("/connection/websocket", func(c *gin.Context) {
		proxy.ServeHTTP(c.Writer, c.Request)
	})
}
