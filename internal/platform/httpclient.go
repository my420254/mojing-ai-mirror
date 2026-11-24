package platform

import (
	"net"
	"net/http"
	"time"
)

// sharedTransport 调优了每个 Host 的最大空闲连接数（默认 Go 标准库仅为 2），
// 防止高并发 SSE / 内部 RPC 场景下频繁新建 TCP 连接并产生大量 TIME_WAIT，
// 同时设置 3 秒 TCP 建连超时实现快速失败（Fail-Fast）。
var sharedTransport = &http.Transport{
	Proxy: http.ProxyFromEnvironment,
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

// NewHTTPClient 返回复用共享高性能连接池的 *http.Client。
func NewHTTPClient(timeout time.Duration) *http.Client {
	return &http.Client{
		Timeout:   timeout,
		Transport: sharedTransport,
	}
}
