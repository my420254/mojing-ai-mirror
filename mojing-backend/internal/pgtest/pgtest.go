// Package pgtest provides real-PostgreSQL contract test helpers for mojing-backend packages.
package pgtest

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
)

// OpenPool connects to MOJING_TEST_DATABASE_URL (or DATABASE_URL) and skips if unset.
func OpenPool(t *testing.T) *pgxpool.Pool {
	t.Helper()
	dsn := strings.TrimSpace(os.Getenv("MOJING_TEST_DATABASE_URL"))
	if dsn == "" {
		dsn = strings.TrimSpace(os.Getenv("DATABASE_URL"))
	}
	if dsn == "" {
		t.Skip("MOJING_TEST_DATABASE_URL / DATABASE_URL not set")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	pool, err := pgxpool.New(ctx, dsn)
	if err != nil {
		t.Fatalf("pgxpool.New: %v", err)
	}
	if err := pool.Ping(ctx); err != nil {
		pool.Close()
		t.Fatalf("pgxpool.Ping: %v", err)
	}
	t.Cleanup(pool.Close)
	return pool
}

// NewUUID generates a random RFC4122 v4 UUID string for isolated test rows.
func NewUUID() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	b[6] = (b[6] & 0x0f) | 0x40
	b[8] = (b[8] & 0x3f) | 0x80
	var out [36]byte
	hex.Encode(out[0:8], b[0:4])
	out[8] = '-'
	hex.Encode(out[9:13], b[4:6])
	out[13] = '-'
	hex.Encode(out[14:18], b[6:8])
	out[18] = '-'
	hex.Encode(out[19:23], b[8:10])
	out[23] = '-'
	hex.Encode(out[24:36], b[10:16])
	return string(out[:])
}

// SeedUser inserts an active user row in backend.users and removes it on t.Cleanup.
func SeedUser(t *testing.T, pool *pgxpool.Pool) string {
	t.Helper()
	uid := NewUUID()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if _, err := pool.Exec(ctx, `
		INSERT INTO backend.users (id, status, created_at, updated_at, deleted)
		VALUES ($1::uuid, 'active', NOW(), NOW(), FALSE)
	`, uid); err != nil {
		t.Fatalf("seed user %s: %v", uid, err)
	}
	t.Cleanup(func() {
		cctx, ccancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer ccancel()
		_, _ = pool.Exec(cctx, `DELETE FROM backend.users WHERE id = $1::uuid`, uid)
	})
	return uid
}

// NewRouter creates a Gin engine with /api/mojing authenticated as userID (unless header X-Test-User overrides or is omitted).
func NewRouter(userID string, register func(api *gin.RouterGroup)) *gin.Engine {
	gin.SetMode(gin.TestMode)
	r := gin.New()
	api := r.Group("/api/mojing", func(c *gin.Context) {
		uid := strings.TrimSpace(c.GetHeader("X-Test-User"))
		if uid == "" {
			uid = userID
		}
		if uid == "ANONYMOUS" {
			c.AbortWithStatusJSON(http.StatusUnauthorized, gin.H{"code": 401, "message": "unauthorized"})
			return
		}
		c.Set("auth.user", auth.User{TokenID: "pgtest-tok", UserID: uid, Platform: "miniprogram"})
		c.Next()
	})
	register(api)
	return r
}

// DoJSON performs an HTTP request against r and returns the recorded response.
func DoJSON(r http.Handler, method, path, body, asUser string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(method, path, strings.NewReader(body))
	if body != "" {
		req.Header.Set("Content-Type", "application/json")
	}
	if asUser != "" {
		req.Header.Set("X-Test-User", asUser)
	}
	w := httptest.NewRecorder()
	r.ServeHTTP(w, req)
	return w
}
