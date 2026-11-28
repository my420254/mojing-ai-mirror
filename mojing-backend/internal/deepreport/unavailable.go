package deepreport

import (
	"strings"

	"mojing-backend/internal/httpx"
)

// maintenance 是深度研究下游服务不可用或数据库投影未就绪时，统一展示给小程序用户的中文降级提示。
const maintenance = "深度报告系统维护中，请稍后重试"

// mapUpstreamError 作为 upstream.Request.MapError 钩子，将 deep_research 服务的底层网络抖动、
// 502/503 网关故障或已知内部不可用错误标识统一收敛为友好的中文维护提示，避免暴露技术细节。
// 若返回 nil，则交由 upstream.Client 回退默认错误码（如 DEEP_RESEARCH_BAD_STATUS）。
func mapUpstreamError(status int, body []byte, transport error) error {
	// 1. 传输层故障匹配：连接拒绝、重置、DNS 解析失败、网络不可达或各类读写超时均统一收敛为维护文案。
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
	// 2. 上游网关/服务不可用状态码（502 Bad Gateway / 503 Service Unavailable）。
	if status == 502 || status == 503 {
		return httpx.Business(maintenance)
	}
	// 3. 响应体关键字匹配：捕捉下游 Postgres 存储不可用、数据库连接错误或页面投影未生成完成场景。
	text := string(body)
	if strings.Contains(text, "CONNECTION_ERROR") ||
		strings.Contains(text, "postgres_store_unavailable") ||
		strings.Contains(text, "页面投影未就绪") {
		return httpx.Business(maintenance)
	}
	return nil
}
