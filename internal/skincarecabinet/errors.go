package skincarecabinet

import (
	"strings"

	"mojing-backend/internal/httpx"
)

const (
	notFoundProduct = "产品不存在或已删除"
	conflictExists  = "该品牌产品已存在，请在全部产品中修改库存或确认录入"
	conflictVersion = "产品已被更新，请刷新后重新确认"
	needRefresh     = "请刷新产品后再编辑"
)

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
