package platform

import (
	"net/http"
	"time"
)

// sharedTransport 调优了每个 Host 的最大空闲连接数（默认 Go 标准库仅为 2），
// 防止高并发 SSE / 内部 RPC 场景下频繁新建 TCP 连接并产生大量 TIME_WAIT。
var sharedTransport = &http.Transport{
	Proxy:                 http.ProxyFromEnvironment,
	MaxIdleConns:          200,
	MaxIdleConnsPerHost:   100,
	IdleConnTimeout:       90 * time.Second,
	TLSHandshakeTimeout:   10 * time.Second,
	ExpectContinueTimeout: 1 * time.Second,
}

// NewHTTPClient 返回复用共享高性能连接池的 *http.Client。
func NewHTTPClient(timeout time.Duration) *http.Client {
	return &http.Client{
		Timeout:   timeout,
		Transport: sharedTransport,
	}
}
