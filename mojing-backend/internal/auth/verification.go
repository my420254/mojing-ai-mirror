package auth

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"log/slog"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

// codeHash 将验证码明文与目标类型、目标值（手机号/邮箱）绑定后计算 SHA-256 摘要，
// 防止数据库只存裸验证码哈希时在不同目标或类型间发生碰撞或跨目标重放。
func codeHash(targetType, target, code string) string {
	sum := sha256.Sum256([]byte("mojing:" + targetType + ":" + target + ":" + code))
	return hex.EncodeToString(sum[:])
}

// otpFailKey 构造某（目标类型 + 业务场景 + 目标账号）在 Redis 中的验证码试错计数键。
func otpFailKey(targetType, target, scene string) string {
	return fmt.Sprintf("otp_fail:%s:%s:%s", targetType, scene, target)
}

// storeVerificationCode 持久化一条新发送的验证码事件记录：
// - 默认有效期 300 秒（5 分钟）；
// - 仅存 codeHash 摘要而不落库明文；
// - 若注入了 Redis 限流器（a.limiter），则清空该目标在当前场景下的历史失败次数计数，避免上一次错误计数影响新下发验证码。
func (a *Authenticator) storeVerificationCode(ctx context.Context, targetType, target, scene, code string, ttl int) (map[string]any, error) {
	if ttl <= 0 {
		ttl = 300
	}
	eventID := uuid.Must(uuid.NewV7()).String()
	expiresAt := time.Now().Add(time.Duration(ttl) * time.Second)
	if _, err := a.pool.Exec(ctx, `
		insert into backend.auth_verification_events
		  (id, target_type, target, scene, code_hash, status, provider, expires_at)
		values ($1,$2,$3,$4,$5,'sent','acceptance',$6)`,
		eventID, targetType, target, scene, codeHash(targetType, target, code), expiresAt); err != nil {
		return nil, err
	}
	// 新发验证码后重置暴力试错计数器
	if a.limiter != nil {
		a.limiter.Clear(ctx, otpFailKey(targetType, target, scene))
	}
	return map[string]any{
		"event_id": eventID, "target_type": targetType, "target": target, "scene": scene,
		"expires_at": expiresAt.Format(time.RFC3339Nano),
	}, nil
}

// verifyCode 校验最新一条未删除的验证码事件：
// 1. 按 sent_at desc 取最新一条验证码记录（旧验证码自然被覆盖作废）；
// 2. 交给状态判定函数 verificationAction 决定动作：
//   - replay：已核销过的验证码禁止二次使用（防重放攻击）；
//   - expire：超过 expiresAt 或状态已过期，写回 status='expired' 并拒绝；
//   - fail：哈希不匹配时通过 Redis IncrWithTTL 累加 10 分钟滑动窗口内的失败次数，达到 5 次即熔断作废当前验证码（防 6 位数字穷举）；
//   - verify：校验通过后清空失败计数器，并将记录状态置为 'verified'。
func (a *Authenticator) verifyCode(ctx context.Context, targetType, target, code, scene string) error {
	var id, status, hash string
	var expiresAt time.Time
	err := a.pool.QueryRow(ctx, `
		select id::text, status, coalesce(code_hash,''), expires_at
		from backend.auth_verification_events
		where target_type = $1 and target = $2 and scene = $3 and deleted = false
		order by sent_at desc
		limit 1`, targetType, target, scene).Scan(&id, &status, &hash, &expiresAt)
	if err == pgx.ErrNoRows {
		return httpx.InvalidParameter("AUTH_OTP_REQUIRED")
	}
	if err != nil {
		return err
	}
	action := verificationAction(status, hash, expiresAt, targetType, target, code)
	switch action {
	case "replay":
		return httpx.InvalidParameter("AUTH_OTP_REPLAYED")
	case "expire":
		// 延迟状态同步：将时间过期但仍处于 sent 的记录标记为 expired
		if _, execErr := a.pool.Exec(ctx, `update backend.auth_verification_events set status = 'expired', updated_at = now() where id = $1`, id); execErr != nil {
			slog.WarnContext(ctx, "auth.otp.mark_expired_failed", "event_id", id, "err", execErr)
		}
		return httpx.InvalidParameter("AUTH_OTP_EXPIRED")
	case "fail":
		if a.limiter != nil {
			// 在 Redis 10 分钟窗口内自增失败计数；若达到 5 次阈值，立即作废数据库中的验证码，迫使用户重新获取
			attempts := a.limiter.IncrWithTTL(ctx, otpFailKey(targetType, target, scene), 10*time.Minute)
			if attempts >= 5 {
				if _, execErr := a.pool.Exec(ctx, `update backend.auth_verification_events set status = 'expired', updated_at = now() where id = $1`, id); execErr != nil {
					slog.WarnContext(ctx, "auth.otp.lockout_mark_expired_failed", "event_id", id, "err", execErr)
				}
				return httpx.InvalidParameter("AUTH_OTP_ATTEMPTS_EXCEEDED")
			}
		}
		if _, execErr := a.pool.Exec(ctx, `update backend.auth_verification_events set updated_at = now() where id = $1`, id); execErr != nil {
			slog.WarnContext(ctx, "auth.otp.touch_failed", "event_id", id, "err", execErr)
		}
		return httpx.InvalidParameter("AUTH_OTP_INVALID")
	default:
		// 验证通过：原子 CAS 标记已核销（verified），防止并发竞态重放
		tag, err := a.pool.Exec(ctx, `
			update backend.auth_verification_events
			set status = 'verified', verified_at = now(), updated_at = now()
			where id = $1 and status <> 'verified'`, id)
		if err != nil {
			return err
		}
		if tag.RowsAffected() == 0 {
			return httpx.InvalidParameter("AUTH_OTP_REPLAYED")
		}
		if a.limiter != nil {
			a.limiter.Clear(ctx, otpFailKey(targetType, target, scene))
		}
		return nil
	}
}

// verificationAction 纯函数实现验证码状态机判定，优先检查重放、再检查过期、最后比对绑定目标的 SHA-256 哈希。
func verificationAction(status, storedHash string, expiresAt time.Time, targetType, target, code string) string {
	if status == "verified" {
		return "replay"
	}
	if time.Now().After(expiresAt) || status == "expired" {
		return "expire"
	}
	if storedHash != codeHash(targetType, target, code) {
		return "fail"
	}
	return "verify"
}

// normalizeScene 规范化验证码业务场景字段，空值默认视为 "login"。
func normalizeScene(scene string) string {
	scene = strings.ToLower(strings.TrimSpace(scene))
	if scene == "" {
		return "login"
	}
	return scene
}

// validScene 白名单校验验证码业务场景，防止非法 scene 污染事件表或绕过限流键隔离。
func validScene(scene string) bool {
	switch scene {
	case "login", "bind", "reset_password":
		return true
	default:
		return false
	}
}
