// 文件定位：动态 map[string]any 请求体安全提取与边界转换工具（internal/device/reqmap.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 由于硬件端/内部桥接接口（/internal/*）及 MQTT JSON 载荷常出现类型宽容（如数字以 float64 或 string 传入）
// 以及字段别名兼容，本文件提供无 panic 的类型萃取与短哈希工具，避免直接类型断言导致崩溃。
package device

import (
	"crypto/sha256"
	"encoding/hex"
	"strconv"
	"strings"

	"mojing-backend/internal/auth"
)

// firstText 返回可变参数中第一个去除首尾空白后非空的字符串；全部为空时返回 ""。
// 常用于兼容 camelCase 与 snake_case 多字段别名优先级兜底。
func firstText(values ...string) string {
	for _, v := range values {
		v = strings.TrimSpace(v)
		if v != "" {
			return v
		}
	}
	return ""
}

// reqString 从 map[string]any 中安全读取字符串字段。
//
// 类型兼容策略：
//   - string: 自动 TrimSpace；
//   - float64（encoding/json 默认将 JSON 数字解码为 float64）: 转为十进制整数字符串；
//   - 其他类型或缺失/nil map: 返回 ""。
func reqString(m map[string]any, key string) string {
	if m == nil {
		return ""
	}
	switch v := m[key].(type) {
	case string:
		return strings.TrimSpace(v)
	case float64:
		return strconv.FormatInt(int64(v), 10)
	default:
		return ""
	}
}

// mapField 从 map[string]any 中安全读取嵌套的子对象 map[string]any。
// 若键不存在、值为 nil 或类型不匹配则返回 nil。
func mapField(m map[string]any, key string) map[string]any {
	if m == nil {
		return nil
	}
	raw, ok := m[key]
	if !ok || raw == nil {
		return nil
	}
	out, ok := raw.(map[string]any)
	if !ok {
		return nil
	}
	return out
}

// intField 从 map[string]any 中安全提取 int64 数值。
// 兼容 JSON 解码产生的 float64、Go 内部传入的 int/int64 以及数字字符串；解析失败时返回 0。
func intField(m map[string]any, key string) int64 {
	if m == nil {
		return 0
	}
	switch v := m[key].(type) {
	case float64:
		return int64(v)
	case int:
		return int64(v)
	case int64:
		return v
	case string:
		n, _ := strconv.ParseInt(strings.TrimSpace(v), 10, 64)
		return n
	default:
		return 0
	}
}

// numericResult 从 map[string]any 中提取可选整数及其存在性标志 (value, ok)。
// 与 intField 的区别在于：能明确区分 "字段缺失/非法"（ok=false）与 "显式传入 0"（0, true），
// 用于硬件状态/回执同步时避免将缺失字段误判为 0 覆盖数据库原有值。
func numericResult(m map[string]any, key string) (int, bool) {
	if m == nil {
		return 0, false
	}
	v, ok := m[key]
	if !ok {
		return 0, false
	}
	switch t := v.(type) {
	case float64:
		return int(t), true
	case int:
		return t, true
	case int64:
		return int(t), true
	case string:
		n, err := strconv.Atoi(strings.TrimSpace(t))
		return n, err == nil
	default:
		return 0, false
	}
}

// hashShort 对敏感或长标识字符串先执行 auth.HashSecret 加盐/标准哈希，再取 SHA-256 十六进制前 12 位。
// 用于生成 device_code、command_id 或 secret_ref 的固定长度非可逆短指纹。
func hashShort(secret string) string {
	sum := sha256.Sum256([]byte(auth.HashSecret(secret)))
	return hex.EncodeToString(sum[:])[:12]
}
