// Package auth ports HotGo's mojing/auth.AuthenticateBearer: opaque access
// tokens stored as SHA-256 hashes in backend.auth_tokens.
package auth

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"log/slog"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
	"io"

	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
)

type User struct {
	TokenID  string
	UserID   string
	Platform string
}

const userKey = "auth.user"

// Current is the user Require stored; handlers behind Require always have one.
func Current(c *gin.Context) User {
	return c.MustGet(userKey).(User)
}

// AvatarUploader stores a user avatar image and returns its stable URL.
type AvatarUploader interface {
	UploadUserImage(ctx context.Context, userID string, src io.Reader, size int64, sourceType, keyPrefix string) (string, error)
}

type Authenticator struct {
	pool   *pgxpool.Pool
	cfg    config.Auth
	avatar AvatarUploader
}

func NewAuthenticator(pool *pgxpool.Pool, cfg config.Auth, avatar AvatarUploader) *Authenticator {
	return &Authenticator{pool: pool, cfg: cfg, avatar: avatar}
}

// Require rejects requests without a live token, answering with write (the
// envelope of the group it guards), and stores the user for Current.
func (a *Authenticator) Require(write func(*gin.Context, any, error)) gin.HandlerFunc {
	return func(c *gin.Context) {
		user, err := a.Authenticate(c.Request.Context(), c.GetHeader("Authorization"))
		if err != nil {
			write(c, nil, err)
			return
		}
		c.Set(userKey, user)
		c.Next()
	}
}

func (a *Authenticator) Authenticate(ctx context.Context, authorization string) (User, error) {
	token := httpx.BearerToken(authorization)
	if token == "" {
		return User{}, httpx.NotAuthorized("AUTH_TOKEN_REQUIRED")
	}
	var u User
	err := a.pool.QueryRow(ctx, `
		select id::text, user_id::text, coalesce(client_platform, '')
		from backend.auth_tokens
		where access_token_hash = $1
		  and deleted = false
		  and revoked_at is null
		  and access_expires_at > now()
	`, HashSecret(token)).Scan(&u.TokenID, &u.UserID, &u.Platform)
	if errors.Is(err, pgx.ErrNoRows) {
		return User{}, httpx.NotAuthorized("AUTH_TOKEN_INVALID")
	}
	if err != nil {
		return User{}, err
	}
	// HotGo wrote last_used_at on every request. Writing at most once a minute
	// keeps the audit value without turning every read into a row update.
	if _, err := a.pool.Exec(ctx, `
		update backend.auth_tokens
		set last_used_at = now(), updated_at = now()
		where id = $1 and (last_used_at is null or last_used_at < now() - interval '1 minute')
	`, u.TokenID); err != nil {
		slog.WarnContext(ctx, "auth token last_used_at update failed", "err", err)
	}
	return u, nil
}

// HashSecret matches HotGo shared.HashSecret so existing tokens keep working.
func HashSecret(secret string) string {
	sum := sha256.Sum256([]byte(secret))
	return hex.EncodeToString(sum[:])
}
