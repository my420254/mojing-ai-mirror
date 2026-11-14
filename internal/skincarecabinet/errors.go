package skincarecabinet

import (
	"strings"

	"mojing-backend/internal/httpx"
)

const (
	// notFoundProduct 为产品不存在或已被软删除时的中文提示文案。
	notFoundProduct = "产品不存在或已删除"
	// conflictExists 为同一用户重复录入相同品牌/名称产品时的冲突提示。
	conflictExists = "该品牌产品已存在，请在全部产品中修改库存或确认录入"
	// conflictVersion 为乐观锁版本号（expectedVersion）不匹配时的并发冲突提示。
	conflictVersion = "产品已被更新，请刷新后重新确认"
	// needRefresh 为 v2 更新接口缺少 expectedVersion 时的客户端参数提示。
	needRefresh = "请刷新产品后再编辑"
)

// mapVaultError 是传递给 upstream.Request.MapError 的皮肤柜领域错误重映射钩子。
// 职责：将下游 skin_vault 服务返回的 HTTP 404 / 409 状态码及错误体精准转换为
// 前端可展示的中文提示（httpx.NotFound / httpx.InvalidParameter）。
//
// 映射规则：
//   - transport != nil：返回 nil，交由 upstream.Client 生成默认 SKIN_VAULT_REQUEST_FAILED；
//   - HTTP 404：返回 httpx.NotFound(notFoundProduct)（注意：通常在 upstream.read 的 case 404 先行处理，此处作为兜底兼容）；
//   - HTTP 409 Conflict：若响应体包含 "PRODUCT_ALREADY_EXISTS" 则返回重复录入提示，
//     否则判定为乐观锁版本冲突，返回刷新提示；
//   - 其余状态码：返回 nil，回退默认 SKIN_VAULT_BAD_STATUS。
func mapVaultError(status int, body []byte, transport error) error {
	if transport != nil {
		return nil
	}
	text := string(body)
	switch status {
	case 404:
		return httpx.NotFound(notFoundProduct)
	case 409:
		if strings.Contains(text, "PRODUCT_ALREADY_EXISTS") {
			return httpx.InvalidParameter(conflictExists)
		}
		return httpx.InvalidParameter(conflictVersion)
	}
	return nil
}
