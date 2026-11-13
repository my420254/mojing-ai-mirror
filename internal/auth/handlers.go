package auth

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"golang.org/x/crypto/bcrypt"

	"mojing-backend/internal/httpx"
)

// RegisterPublic mounts login/register/refresh routes that must stay outside
// Require. RegisterProtected mounts me/logout/profile behind Require.
func (a *Authenticator) RegisterPublic(g *gin.RouterGroup) {
	g.POST("/auth/password-register", a.passwordRegister)
	g.POST("/auth/password-login", a.passwordLogin)
	g.POST("/auth/refresh", a.refresh)
	g.POST("/auth/verification-codes/send", a.sendVerificationCode)
	g.POST("/auth/wechat-miniprogram-login", a.wechatMiniProgramLogin)
	g.POST("/auth/phone-code-login", a.phoneCodeLogin)
	g.POST("/auth/email-code-login", a.emailCodeLogin)
}

func (a *Authenticator) RegisterProtected(g *gin.RouterGroup) {
	g.POST("/auth/logout", a.logout)
	g.GET("/auth/me", a.me)
	g.GET("/user/profile", a.me)
	g.POST("/user/profile", a.updateProfile)
	g.POST("/user/avatar", a.uploadAvatar)
	g.POST("/user/mobile", a.rebindMobile)
}

type passwordBody struct {
	Username       string `json:"username" binding:"required"`
	Password       string `json:"password" binding:"required,min=8"`
	ClientPlatform string `json:"client_platform"`
	ClientID       string `json:"client_id"`
	Nickname       string `json:"nickname"`
}

type loginBody struct {
	Username       string `json:"username" binding:"required"`
	Password       string `json:"password" binding:"required"`
	ClientPlatform string `json:"client_platform"`
	ClientID       string `json:"client_id"`
}

type refreshBody struct {
	RefreshToken string `json:"refresh_token" binding:"required"`
	ClientID     string `json:"client_id"`
}

type profileBody struct {
	Nickname  *string `json:"nickname"`
	AvatarURL *string `json:"avatar_url"`
	Locale    *string `json:"locale"`
	Timezone  *string `json:"timezone"`
}

func (a *Authenticator) passwordRegister(c *gin.Context) {
	var body passwordBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	username := normalizeUsername(body.Username)
	if username == "" {
		httpx.AppJSON(c, nil, httpx.InvalidParameter("AUTH_PASSWORD_INVALID"))
		return
	}
	hash, err := bcrypt.GenerateFromPassword([]byte(body.Password), bcrypt.DefaultCost)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	userID, identityID := uuid.NewString(), uuid.NewString()
	platform := normalizePlatform(body.ClientPlatform)
	ctx := c.Request.Context()
	tx, err := a.pool.Begin(ctx)
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	defer tx.Rollback(ctx)
	if err := insertUsernameUser(ctx, tx, userID, identityID, username, string(hash), body.Nickname, channelFromPlatform(platform)); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	if err := tx.Commit(ctx); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	out, err := a.issueToken(ctx, userID, identityID, platform, body.ClientID, "password_register", c.ClientIP(), c.Request.UserAgent())
	httpx.AppJSON(c, out, err)
}

func (a *Authenticator) passwordLogin(c *gin.Context) {
	var body loginBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	username := normalizeUsername(body.Username)
	var userID, identityID, passwordHash string
	err := a.pool.QueryRow(c.Request.Context(), `
		select u.id::text, ai.id::text, coalesce(u.password_hash, '')
		from backend.users u
		join backend.auth_identities ai on ai.user_id = u.id and ai.deleted = false
		where u.deleted = false and lower(u.username) = $1
		  and ai.identity_type = 'username' and ai.subject = $1
		limit 1`, username).Scan(&userID, &identityID, &passwordHash)
	if err != nil || bcrypt.CompareHashAndPassword([]byte(passwordHash), []byte(body.Password)) != nil {
		httpx.AppJSON(c, nil, httpx.NotAuthorized("AUTH_PASSWORD_INVALID"))
		return
	}
	out, err := a.issueToken(c.Request.Context(), userID, identityID, normalizePlatform(body.ClientPlatform), body.ClientID, "password", c.ClientIP(), c.Request.UserAgent())
	httpx.AppJSON(c, out, err)
}

func (a *Authenticator) refresh(c *gin.Context) {
	var body refreshBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	ctx := c.Request.Context()
	var tokenID, userID, identityID, platform string
	err := a.pool.QueryRow(ctx, `
		select id::text, user_id::text, identity_id::text, coalesce(client_platform,'')
		from backend.auth_tokens
		where refresh_token_hash = $1 and deleted = false and revoked_at is null and refresh_expires_at > now()`,
		HashSecret(body.RefreshToken)).Scan(&tokenID, &userID, &identityID, &platform)
	if err != nil {
		httpx.AppJSON(c, nil, httpx.NotAuthorized("AUTH_REFRESH_INVALID"))
		return
	}
	if _, err := a.pool.Exec(ctx, `update backend.auth_tokens set revoked_at = now(), revoke_reason = 'refreshed', updated_at = now() where id = $1`, tokenID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	out, err := a.issueToken(ctx, userID, identityID, platform, body.ClientID, "refresh", c.ClientIP(), c.Request.UserAgent())
	httpx.AppJSON(c, out, err)
}

func (a *Authenticator) logout(c *gin.Context) {
	user := Current(c)
	if _, err := a.pool.Exec(c.Request.Context(), `update backend.auth_tokens set revoked_at = now(), revoke_reason = 'logout', updated_at = now() where id = $1`, user.TokenID); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{"logged_out": true}, nil)
}

func (a *Authenticator) me(c *gin.Context) {
	profile, err := a.userProfile(c.Request.Context(), Current(c).UserID)
	httpx.AppJSON(c, profile, err)
}

func (a *Authenticator) updateProfile(c *gin.Context) {
	var body profileBody
	if err := c.ShouldBindJSON(&body); err != nil {
		httpx.AppJSON(c, nil, httpx.BindError(err))
		return
	}
	user := Current(c)
	if _, err := a.pool.Exec(c.Request.Context(), `
		update backend.users
		set nickname = coalesce($2, nickname),
		    avatar_url = coalesce($3, avatar_url),
		    locale = coalesce($4, locale),
		    timezone = coalesce($5, timezone),
		    updated_at = now()
		where id = $1 and deleted = false`,
		user.UserID, body.Nickname, body.AvatarURL, body.Locale, body.Timezone); err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	profile, err := a.userProfile(c.Request.Context(), user.UserID)
	httpx.AppJSON(c, profile, err)
}

func (a *Authenticator) issueToken(ctx context.Context, userID, identityID, platform, clientID, loginMethod, ip, ua string) (gin.H, error) {
	access, refresh := "acc_"+randomToken(), "ref_"+randomToken()
	if clientID == "" {
		clientID = platform + ":" + HashSecret(access)[:12]
	}
	if ip == "" {
		ip = "127.0.0.1"
	}
	accessExp := time.Now().Add(2 * time.Hour)
	refreshExp := time.Now().Add(30 * 24 * time.Hour)
	if _, err := a.pool.Exec(ctx, `
		insert into backend.auth_tokens
		  (id, user_id, identity_id, client_id, client_platform, access_token_hash, refresh_token_hash,
		   access_expires_at, refresh_expires_at, last_ip, last_user_agent)
		values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::inet,$11)`,
		uuid.NewString(), userID, nullUUID(identityID), clientID, platform,
		HashSecret(access), HashSecret(refresh), accessExp, refreshExp, ip, ua); err != nil {
		return nil, err
	}
	profile, err := a.userProfile(ctx, userID)
	if err != nil {
		return nil, err
	}
	return gin.H{
		"access_token": access, "refresh_token": refresh,
		"access_expires_at":  accessExp.Format(time.RFC3339Nano),
		"refresh_expires_at": refreshExp.Format(time.RFC3339Nano),
		"token_type":         "Bearer", "client_platform": platform, "login_method": loginMethod,
		"user": profile,
	}, nil
}

func (a *Authenticator) userProfile(ctx context.Context, userID string) (gin.H, error) {
	var mobile, email, username, nickname, avatar, locale, tz *string
	var hasWechatMini, hasWechatApp, hasPhone, hasEmail, hasUsername, hasDevice bool
	var boundCount int
	err := a.pool.QueryRow(ctx, `
		select mobile, email, username, nickname, avatar_url, locale, timezone,
		       has_wechat_miniapp_identity, has_wechat_app_identity, has_phone_identity, has_email_identity,
		       has_username_identity, has_bound_device, bound_device_count
		from backend.users where id = $1 and deleted = false`, userID).
		Scan(&mobile, &email, &username, &nickname, &avatar, &locale, &tz,
			&hasWechatMini, &hasWechatApp, &hasPhone, &hasEmail, &hasUsername, &hasDevice, &boundCount)
	if err == pgx.ErrNoRows {
		return nil, httpx.NotFound("USER_NOT_FOUND")
	}
	if err != nil {
		return nil, err
	}
	return gin.H{
		"user_id": userID,
		"profile": gin.H{
			"nickname": deref(nickname), "avatar_url": deref(avatar),
			"locale": deref(locale), "timezone": deref(tz),
		},
		"identity_summary": gin.H{
			"has_wechat_miniprogram": hasWechatMini, "has_wechat_app": hasWechatApp,
			"has_phone": hasPhone, "has_email": hasEmail, "has_username": hasUsername,
			"mobile_masked": maskMobile(deref(mobile)), "email_masked": maskEmail(deref(email)),
			"username": deref(username),
		},
		"device_summary": gin.H{"has_bound_device": hasDevice, "bound_device_count": boundCount},
	}, nil
}

func normalizeUsername(v string) string { return strings.ToLower(strings.TrimSpace(v)) }

func normalizePlatform(p string) string {
	switch strings.ToLower(strings.TrimSpace(p)) {
	case "ios", "android", "harmony", "web", "miniprogram", "mini_program", "wechat_miniprogram":
		if p == "mini_program" || p == "wechat_miniprogram" {
			return "miniprogram"
		}
		return strings.ToLower(strings.TrimSpace(p))
	default:
		return "app"
	}
}

func randomToken() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	return hex.EncodeToString(b[:])
}

func nullIfEmpty(s string) any {
	if strings.TrimSpace(s) == "" {
		return nil
	}
	return s
}

func nullUUID(s string) any {
	if s == "" {
		return nil
	}
	return s
}

func deref(p *string) string {
	if p == nil {
		return ""
	}
	return *p
}

func maskMobile(m string) string {
	m = strings.TrimSpace(m)
	if len(m) < 7 {
		return m
	}
	return m[:3] + "****" + m[len(m)-4:]
}

func maskEmail(e string) string {
	e = strings.TrimSpace(e)
	at := strings.IndexByte(e, '@')
	if at <= 1 {
		return e
	}
	return e[:1] + "***" + e[at:]
}
