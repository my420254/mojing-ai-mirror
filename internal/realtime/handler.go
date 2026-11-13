// Package realtime issues Centrifugo connection tokens for the mini program.
package realtime

import (
	"strings"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/golang-jwt/jwt/v5"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/platform"
)

type Handler struct {
	secret string
}

func New(cfg config.Centrifuge) *Handler {
	return &Handler{secret: strings.TrimSpace(cfg.TokenHMACSecretKey)}
}

func (h *Handler) Register(g *gin.RouterGroup) {
	g.POST("/realtime/token", h.token)
}

type tokenBody struct {
	Channels []string `json:"channels"`
}

func (h *Handler) token(c *gin.Context) {
	if h.secret == "" {
		httpx.AppJSON(c, nil, httpx.Internal("REALTIME_TOKEN_SECRET_UNRESOLVED"))
		return
	}
	var body tokenBody
	if c.Request.ContentLength > 0 {
		if err := c.ShouldBindJSON(&body); err != nil {
			httpx.AppJSON(c, nil, httpx.BindError(err))
			return
		}
	}
	user := auth.Current(c)
	allowed := allowedChannels(user.UserID)
	channels := normalizeChannels(body.Channels)
	if len(channels) == 0 {
		channels = allowed
	}
	allowedSet := make(map[string]bool, len(allowed))
	for _, ch := range allowed {
		allowedSet[ch] = true
	}
	for _, ch := range channels {
		if !allowedSet[ch] {
			httpx.AppJSON(c, nil, httpx.NotAuthorized("REALTIME_CHANNEL_DENIED"))
			return
		}
	}
	expiresAt := time.Now().Add(15 * time.Minute)
	token, err := jwt.NewWithClaims(jwt.SigningMethodHS256, jwt.MapClaims{
		"sub":      user.UserID,
		"channels": channels,
		"trace_id": platform.TraceID(c.Request.Context()),
		"iat":      time.Now().Unix(),
		"exp":      expiresAt.Unix(),
	}).SignedString([]byte(h.secret))
	if err != nil {
		httpx.AppJSON(c, nil, err)
		return
	}
	httpx.AppJSON(c, gin.H{
		"token":      token,
		"user_id":    user.UserID,
		"channels":   channels,
		"expires_at": expiresAt.Format(time.RFC3339Nano),
	}, nil)
}

func allowedChannels(userID string) []string {
	prefix := "user:" + userID + ":"
	return []string{
		prefix + "tasks",
		prefix + "devices",
		prefix + "messages",
		prefix + "notifications",
	}
}

func normalizeChannels(channels []string) []string {
	out := make([]string, 0, len(channels))
	seen := map[string]bool{}
	for _, ch := range channels {
		ch = strings.TrimSpace(ch)
		if ch == "" || seen[ch] {
			continue
		}
		seen[ch] = true
		out = append(out, ch)
	}
	return out
}
