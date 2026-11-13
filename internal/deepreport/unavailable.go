package deepreport

import (
	"strings"

	"mojing-backend/internal/httpx"
)

const maintenance = "深度报告系统维护中，请稍后重试"

// mapUpstreamError remaps deep-research outages to the same Chinese message
// the mini program already shows. Returns nil to keep the default code.
func mapUpstreamError(status int, body []byte, transport error) error {
	if transport != nil {
		msg := strings.ToLower(transport.Error())
		for _, n := range []string{
			"connection refused", "connection reset", "no such host",
			"network is unreachable", "i/o timeout", "timeout awaiting response",
			"context deadline exceeded",
		} {
			if strings.Contains(msg, n) {
				return httpx.Business(maintenance)
			}
		}
		return nil
	}
	if status == 502 || status == 503 {
		return httpx.Business(maintenance)
	}
	text := string(body)
	if strings.Contains(text, "CONNECTION_ERROR") ||
		strings.Contains(text, "postgres_store_unavailable") ||
		strings.Contains(text, "页面投影未就绪") {
		return httpx.Business(maintenance)
	}
	return nil
}
