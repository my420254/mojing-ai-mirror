package platform

import (
	"net"
	"net/http"
	"strings"
	"time"

	"github.com/go-resty/resty/v2"
)

// sharedTransport 调优了每个 Host 的最大空闲连接数（默认 Go 标准库仅为 2），
// 显式设置 Proxy: nil 剥离宿主机 HTTP_PROXY/HTTPS_PROXY 环境变量，防止本地/内网及直连请求被代理劫持；
// 同时设置 3 秒 TCP 建连超时实现快速失败（Fail-Fast）。
var sharedTransport = &http.Transport{
	Proxy: nil,
	DialContext: (&net.Dialer{
		Timeout:   3 * time.Second,
		KeepAlive: 30 * time.Second,
	}).DialContext,
	MaxIdleConns:          200,
	MaxIdleConnsPerHost:   100,
	IdleConnTimeout:       90 * time.Second,
	TLSHandshakeTimeout:   10 * time.Second,
	ExpectContinueTimeout: 1 * time.Second,
}

// SharedTransport 返回全局共享、已剥离环境变量代理（Proxy: nil）的 *http.Transport。
func SharedTransport() *http.Transport {
	return sharedTransport
}

// NewHTTPClient 返回复用共享高性能无代理连接池的 *http.Client。
func NewHTTPClient(timeout time.Duration) *http.Client {
	return &http.Client{
		Timeout:   timeout,
		Transport: sharedTransport,
	}
}

// NewRestyClient 返回基于共享无代理连接池（Proxy: nil）的 *resty.Client。
func NewRestyClient(baseURL string, timeout time.Duration) *resty.Client {
	client := resty.NewWithClient(NewHTTPClient(timeout))
	if trimmed := strings.TrimRight(strings.TrimSpace(baseURL), "/"); trimmed != "" {
		client.SetBaseURL(trimmed)
	}
	return client
}
