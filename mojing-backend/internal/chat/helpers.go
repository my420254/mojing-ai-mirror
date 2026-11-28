// 本文件（helpers.go）提供 chat 包内部复用的基础辅助函数：
// 包含短哈希 ID 生成、随机令牌生成、SQL 空串转 NULL、时间 RFC3339Nano 格式化、
// 会话类型编码双向映射以及消息列表逆序工具。
package chat

import (
	"crypto/sha256"
	"encoding/hex"
	"strings"

	"mojing-backend/internal/dbutil"
)

// hashShort 对输入字符串计算 SHA-256 并截取前 12 位十六进制字符，用于生成短小可读的业务 ID 后缀。
func hashShort(value string) string {
	sum := sha256.Sum256([]byte(value))
	return hex.EncodeToString(sum[:])[:12]
}

// randomToken 生成 24 字节（48 位 hex）高熵令牌。
func randomToken() string { return dbutil.RandomHexToken(24) }

var (
	nullText   = dbutil.NullText
	firstText  = dbutil.FirstText
	isoTime    = dbutil.ISOTime
	isoTimePtr = dbutil.ISOTimePtr
)

// sessionTypeCode 将字符串会话类型映射为小程序前端兼容的整数枚举：
// 0=app_chat, 1=hardware_dialogue, 2=deep_report, 3=skin_diary。
func sessionTypeCode(sessionType string) int {
	switch strings.TrimSpace(sessionType) {
	case "skin_diary":
		return 3
	case "deep_report":
		return 2
	case "hardware_dialogue":
		return 1
	default:
		return 0
	}
}

// sessionTypeFromCode 将查询参数中的整型 type 映射回后端标准 session_type 字符串，默认 "app_chat"。
func sessionTypeFromCode(code int) string {
	switch code {
	case 1:
		return "hardware_dialogue"
	case 2:
		return "deep_report"
	case 3:
		return "skin_diary"
	default:
		return "app_chat"
	}
}

// reverseMessages 返回消息切片的新逆序副本（不原地修改输入切片）：
// 数据库分页查询通常按 seq DESC 取最近 N 条，返回前再反转为时间正序（旧 -> 新）供聊天窗口渲染。
func reverseMessages(messages []map[string]any) []map[string]any {
	out := append([]map[string]any(nil), messages...)
	for left, right := 0, len(out)-1; left < right; left, right = left+1, right-1 {
		out[left], out[right] = out[right], out[left]
	}
	return out
}
