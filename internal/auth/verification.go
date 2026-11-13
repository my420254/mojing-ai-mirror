package auth

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"mojing-backend/internal/httpx"
)

func codeHash(targetType, target, code string) string {
	sum := sha256.Sum256([]byte("mojing:" + targetType + ":" + target + ":" + code))
	return hex.EncodeToString(sum[:])
}

func (a *Authenticator) storeVerificationCode(ctx context.Context, targetType, target, scene, code string, ttl int) (map[string]any, error) {
	if ttl <= 0 {
		ttl = 300
	}
	eventID := uuid.NewString()
	expiresAt := time.Now().Add(time.Duration(ttl) * time.Second)
	if _, err := a.pool.Exec(ctx, `
		insert into backend.auth_verification_events
		  (id, target_type, target, scene, code_hash, status, provider, expires_at)
		values ($1,$2,$3,$4,$5,'sent','acceptance',$6)`,
		eventID, targetType, target, scene, codeHash(targetType, target, code), expiresAt); err != nil {
		return nil, err
	}
	return map[string]any{
		"event_id": eventID, "target_type": targetType, "target": target, "scene": scene,
		"expires_at": expiresAt.Format(time.RFC3339Nano),
	}, nil
}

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
		_, _ = a.pool.Exec(ctx, `update backend.auth_verification_events set status = 'expired', updated_at = now() where id = $1`, id)
		return httpx.InvalidParameter("AUTH_OTP_EXPIRED")
	case "fail":
		_, _ = a.pool.Exec(ctx, `update backend.auth_verification_events set updated_at = now() where id = $1`, id)
		return httpx.InvalidParameter("AUTH_OTP_INVALID")
	default:
		_, err := a.pool.Exec(ctx, `
			update backend.auth_verification_events
			set status = 'verified', verified_at = now(), updated_at = now()
			where id = $1`, id)
		return err
	}
}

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

func normalizeScene(scene string) string {
	scene = strings.ToLower(strings.TrimSpace(scene))
	if scene == "" {
		return "login"
	}
	return scene
}

func validScene(scene string) bool {
	switch scene {
	case "login", "bind", "reset_password":
		return true
	default:
		return false
	}
}
