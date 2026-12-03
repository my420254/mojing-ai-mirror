// 文件定位：设备模块公共参数解析、防碰撞短哈希与咨询锁辅助工具（internal/device/utils.go）。
package device

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"log/slog"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/dbutil"
	"mojing-backend/internal/httpx"
	"strconv"
	"strings"
	"time"
)

var firstText = dbutil.FirstText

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

var intField = dbutil.Int64Field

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

const defaultPairingSessionTTLSeconds = 30 * 60

// randomToken 生成 24 字节密码学安全随机 hex 串（48 位）。
func randomToken() string { return dbutil.RandomHexToken(24) }

// bindSource 将认证上下文中的客户端平台标识归一化为绑定/指令来源枚举（"miniapp" 或 "app"）。
func bindSource(platform string) string {
	switch strings.TrimSpace(platform) {
	case "wechat_miniprogram", "wechat_miniapp":
		return "miniapp"
	default:
		return "app"
	}
}

// pairingSessionTTLSeconds 返回配网会话过期秒数（当前固定为 1800 秒）。
func pairingSessionTTLSeconds() int { return defaultPairingSessionTTLSeconds }

// inSet 判断 value 是否属于 allowed 白名单切片中的任意值。
func inSet(value string, allowed ...string) bool {
	for _, a := range allowed {
		if value == a {
			return true
		}
	}
	return false
}

var nullText = dbutil.NullText

// ensureUserHasPhone 校验发起首次配网或绑定设备操作的用户是否已完成手机号实名绑定。
// 未找到用户返回 USER_NOT_FOUND；未绑定手机号返回业务错误 USER_PHONE_REQUIRED（合规实名要求）。
func (h *Handler) ensureUserHasPhone(ctx context.Context, userID string) error {
	var hasPhone bool
	var mobile string
	err := h.pool.QueryRow(ctx, `
		select has_phone_identity, coalesce(mobile,'')
		from backend.users
		where id=$1 and deleted=false
	`, userID).Scan(&hasPhone, &mobile)
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.NotFound("USER_NOT_FOUND")
	}
	if err != nil {
		return err
	}
	if !hasPhone || strings.TrimSpace(mobile) == "" {
		return httpx.Business("USER_PHONE_REQUIRED")
	}
	return nil
}

// lockPairingDevice 在当前事务内基于设备物理标识（优先 device_sn，回退 id）获取 PostgreSQL 事务级咨询锁。
// 用于串行化同一台设备并发的激活（activateDevice）与用户绑定（bindDevice）事务，
// 事务提交或回滚时锁会自动释放，从根源上杜绝设备被并发激活/抢绑的竞态条件。
func lockPairingDevice(ctx context.Context, tx pgx.Tx, deviceID string) error {
	var identity string
	err := tx.QueryRow(ctx, `
		select coalesce(nullif(device_sn,''), id::text)
		from backend.devices where id=$1 and deleted=false
	`, deviceID).Scan(&identity)
	if errors.Is(err, pgx.ErrNoRows) {
		return httpx.NotFound("DEVICE_NOT_FOUND")
	}
	if err != nil {
		return err
	}
	if identity == "" {
		return httpx.NotFound("DEVICE_NOT_FOUND")
	}
	// hashtextextended(..., 0) 生成 64 位哈希整数作为 pg_advisory_xact_lock 锁键，显著降低哈希碰撞概率。
	_, err = tx.Exec(ctx, `select pg_advisory_xact_lock(hashtextextended('device-pairing:' || $1::text, 0))`, identity)
	return err
}

// acquireAdvisoryLock 从连接池独占借出一条连接并获取 PostgreSQL 会话级咨询锁（pg_advisory_lock）。
//
// 适用场景：需要跨越多段 SQL/外部 I/O（如 unbindForUser 中先发 MQTT 解绑指令再开事务撤权）的互斥串行化。
// 注意事项：
//   - 必须在同一条 *pgxpool.Conn 上执行 lock 与 unlock，否则会话级锁无法释放甚至导致连接池泄漏；
//   - 返回的释放闭包使用独立的 2 秒 context.Background() 超时上下文执行 pg_advisory_unlock 并归还连接，
//     即使上层 HTTP ctx 已被取消也能安全释放锁资源。
func acquireAdvisoryLock(ctx context.Context, pool *pgxpool.Pool, key string) (func(), error) {
	conn, err := pool.Acquire(ctx)
	if err != nil {
		return nil, err
	}
	if _, err := conn.Exec(ctx, `select pg_advisory_lock(hashtextextended($1, 0))`, key); err != nil {
		conn.Release()
		return nil, err
	}
	return func() {
		unlockCtx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		if _, unlockErr := conn.Exec(unlockCtx, `select pg_advisory_unlock(hashtextextended($1, 0))`, key); unlockErr != nil {
			slog.WarnContext(unlockCtx, "pg_advisory_unlock failed", "key", key, "err", unlockErr)
		}
		conn.Release()
	}, nil
}

// validCommandID 校验指令流水号格式：长度 1~128 位，仅允许 ASCII 字母、数字及 "_.:-" 安全字符。
// 防止特殊字符注入或超长字符串污染日志与 MQTT 载荷。
func validCommandID(commandID string) bool {
	if len(commandID) < 1 || len(commandID) > 128 {
		return false
	}
	for _, r := range commandID {
		if (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') || strings.ContainsRune("_.:-", r) {
			continue
		}
		return false
	}
	return true
}

// rejectTerminalLifecycle 拦截已进入不可逆终态（disabled 禁用 / retired 报废）的设备操作。
func rejectTerminalLifecycle(state string) error {
	switch state {
	case "disabled":
		return httpx.Business("DEVICE_DISABLED")
	case "retired":
		return httpx.Business("DEVICE_RETIRED")
	default:
		return nil
	}
}
