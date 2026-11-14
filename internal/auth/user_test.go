package auth

import (
	"context"
	"os"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"

	"mojing-backend/internal/cache"
	"mojing-backend/internal/config"
	"mojing-backend/internal/ratelimit"
)

func TestHashSecretMatchesHotGo(t *testing.T) {
	// sha256("abc"), the value HotGo shared.HashSecret stores for token "abc".
	const want = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
	if got := HashSecret("abc"); got != want {
		t.Fatalf("HashSecret = %s", got)
	}
}

func TestAuthenticateRejectsMissingTokenWithoutDB(t *testing.T) {
	a := NewAuthenticator(nil, config.Auth{}, nil)
	for _, header := range []string{"", "Basic abc", "Bearer "} {
		if _, err := a.Authenticate(context.Background(), header); err == nil || err.Error() != "AUTH_TOKEN_REQUIRED" {
			t.Fatalf("header %q: err = %v", header, err)
		}
	}
}

func TestAuthenticateUsesRedisCacheAndInvalidation(t *testing.T) {
	addr := os.Getenv("REDIS_TEST_ADDR")
	if addr == "" {
		addr = "127.0.0.1:16379"
	}
	rdb := redis.NewClient(&redis.Options{Addr: addr, DB: 14})
	defer rdb.Close()
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	if err := rdb.Ping(ctx).Err(); err != nil {
		t.Skipf("redis unavailable at %s: %v", addr, err)
	}

	ns := "auth-unit-" + t.Name()
	store := cache.New(rdb, ns)
	lim := ratelimit.New(rdb, "rl:"+ns)
	a := NewAuthenticator(nil, config.Auth{}, nil).WithInfra(store, lim)

	secret := "unit-token-secret"
	hash := HashSecret(secret)
	defer store.Delete(context.Background(), tokenCacheKey(hash))

	_, err := cache.GetOrLoadJSON(context.Background(), store, "auth_token", tokenCacheKey(hash),
		time.Minute, 0, func(context.Context) (User, error) {
			return User{TokenID: "tid-1", UserID: "uid-1", Platform: "wechat_miniprogram"}, nil
		}, nil, nil)
	if err != nil {
		t.Fatalf("warm token cache: %v", err)
	}

	got, err := a.Authenticate(context.Background(), "Bearer "+secret)
	if err != nil {
		t.Fatalf("Authenticate from cache failed: %v", err)
	}
	if got.UserID != "uid-1" || got.TokenID != "tid-1" {
		t.Fatalf("unexpected cached user: %+v", got)
	}

	a.invalidateToken(context.Background(), hash)
	if exists, _ := rdb.Exists(context.Background(), store.Key(tokenCacheKey(hash))).Result(); exists != 0 {
		t.Fatalf("expected invalidated token key to be deleted")
	}

	// Verify OTP attempt counter works through Limiter.
	key := otpFailKey("phone", "13800138000", "login")
	lim.Clear(context.Background(), key)
	defer lim.Clear(context.Background(), key)
	if n := lim.IncrWithTTL(context.Background(), key, time.Minute); n != 1 {
		t.Fatalf("expected attempt 1, got %d", n)
	}
	lim.Clear(context.Background(), key)
	if n := lim.IncrWithTTL(context.Background(), key, time.Minute); n != 1 {
		t.Fatalf("expected reset attempt count to restart at 1, got %d", n)
	}
}
