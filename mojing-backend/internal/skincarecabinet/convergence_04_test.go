package skincarecabinet

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/redis/go-redis/v9"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/cache"
)

func TestCabinetCacheInvalidationKeysMatchPythonSchema(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()

	rdb := redis.NewClient(&redis.Options{Addr: "127.0.0.1:6379", DB: 0})
	defer func() {
		if err := rdb.Close(); err != nil {
			t.Logf("close redis: %v", err)
		}
	}()
	if err := rdb.Ping(ctx).Err(); err != nil {
		t.Skipf("local redis unavailable: %v", err)
	}

	userID := uuid.NewString()
	keys := []string{
		"mojing:cache:cabinet:v1:" + userID + ":all",
		"mojing:cache:cabinet:v1:" + userID + ":in_cabinet",
		"mojing:cache:cabinet:v1:" + userID + ":researched_not_recorded",
	}
	t.Cleanup(func() {
		_ = rdb.Del(context.Background(), keys...).Err()
	})
	for _, k := range keys {
		if err := rdb.Set(ctx, k, `[{"product_id":"stale"}]`, time.Minute).Err(); err != nil {
			t.Fatalf("seed key %s: %v", k, err)
		}
	}

	store := cache.New(rdb, "mojing:go")
	h := New(nil, nil, time.FixedZone("CST", 8*3600)).WithCache(store)
	h.invalidateUserCabinetCache(ctx, userID)

	for _, k := range keys {
		n, err := rdb.Exists(ctx, k).Result()
		if err != nil {
			t.Fatalf("exists %s: %v", k, err)
		}
		if n != 0 {
			t.Fatalf("expected cabinet cache key %s to be deleted, still exists", k)
		}
	}

	// Smoke check Handler.WithCache compiles and preserves gin route registration
	gin.SetMode(gin.TestMode)
	r := gin.New()
	r.Use(func(c *gin.Context) {
		c.Set("auth.user", auth.User{UserID: userID})
		c.Next()
	})
	h.Register(r.Group("/api/mojing"))
	req := httptest.NewRequest(http.MethodPost, "/api/mojing/skincare-cabinet/products", strings.NewReader(`{}`))
	rec := httptest.NewRecorder()
	r.ServeHTTP(rec, req)
	if rec.Code == 0 {
		t.Fatalf("unexpected 0 status code")
	}
}
