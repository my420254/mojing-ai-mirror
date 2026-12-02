package platform

import "github.com/google/uuid"

// NewUUIDv7 生成符合 RFC 9562 的 128 位时间有序 UUIDv7 字符串（36 字符），
// 用于边缘网关权威 X-Trace-Id 与服务端 PostgreSQL 主键生成，避免随机 UUIDv4 引起的 B+ 树页分裂。
func NewUUIDv7() string {
	return uuid.Must(uuid.NewV7()).String()
}
