// 文件定位：设备领域公共基础辅助工具与分布式咨询锁（internal/device/helpers.go）。
// 在三端架构（Mini Program <-> mojing-backend <-> mojing_agent <-> virtual-mirror）中，
// 提供密码学安全随机令牌生成、平台来源映射、用户手机号前置校验、用户绑定摘要冗余刷新、
// PostgreSQL 事务级/会话级咨询锁（pg_advisory_xact_lock / pg_advisory_lock）以及指令 ID/终态校验工具。
package device

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/httpx"
)

// defaultPairingSessionTTLSeconds 定义配网会话默认有效时长（30 分钟，单位：秒）。
const defaultPairingSessionTTLSeconds = 30 * 60

// randomToken 生成 24 字节密码学安全随机数并编码为 48 位小写十六进制字符串。
// 若底层系统熵源异常退化，回退使用去掉连字符的 UUID v4（32 位十六进制），保证永不阻塞或返回空串。
func randomToken() string {
	buf := make([]byte, 24)
	if _, err := rand.Read(buf); err != nil {
		return strings.ReplaceAll(uuid.NewString(), "-", "")
	}
	return hex.EncodeToString(buf)
}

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

// nullText 将空白字符串转换为 nil（对应数据库 SQL NULL），非空字符串则 TrimSpace 后返回。
func nullText(s string) any {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil
	}
	return s
}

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

// refreshUserDeviceSummary 非事务版本：重算并刷新 backend.users 表中的设备绑定反范式汇总字段。
// 使用 CTE 一次查询聚合活跃绑定数量、主设备信息以及 bound_devices_snapshot JSONB 快照，避免 N+1 查询。
func (h *Handler) refreshUserDeviceSummary(ctx context.Context, userID string) error {
	_, err := h.pool.Exec(ctx, `
		with active as (
		  select b.*, d.device_code, d.device_type, d.display_name, d.lifecycle_status, d.current_firmware_version
		  from backend.user_device_bindings b
		  join backend.devices d on d.id = b.device_id and d.deleted = false
		  where b.user_id = $1 and b.status = 'active' and b.deleted = false
		), primary_device as (
		  select * from active order by is_primary desc, bound_at desc limit 1
		), summary as (
		  select count(*)::int as bound_count,
		         coalesce(jsonb_agg(jsonb_build_object(
		           'device_id', device_id,
		           'device_code', device_code,
		           'display_name', display_name,
		           'device_type', device_type,
		           'lifecycle_status', lifecycle_status,
		           'is_primary', is_primary,
		           'bound_at', bound_at
		         ) order by is_primary desc, bound_at desc), '[]'::jsonb) as snapshot
		  from active
		)
		update backend.users u
		set has_bound_device = summary.bound_count > 0,
		    bound_device_count = summary.bound_count,
		    primary_device_id = p.device_id,
		    primary_device_code = p.device_code,
		    primary_device_name = p.display_name,
		    primary_device_type = p.device_type,
		    primary_device_lifecycle_status = p.lifecycle_status,
		    primary_device_firmware_version = p.current_firmware_version,
		    primary_device_bound_at = p.bound_at,
		    bound_devices_snapshot = summary.snapshot,
		    updated_at = now()
		from summary
		left join primary_device p on true
		where u.id = $1
	`, userID)
	return err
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
		_, _ = conn.Exec(unlockCtx, `select pg_advisory_unlock(hashtextextended($1, 0))`, key)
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
