package ratelimit

import (
	"context"
	"os"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"
)

func TestLimiterBypassWithoutRedis(t *testing.T) {
	l := New(nil, "test")
	d := l.AllowSlidingWindow(context.Background(), "auth", "127.0.0.1", 5, time.Minute)
	if !d.Allowed {
		t.Fatalf("expected nil redis limiter to allow cleanly")
	}
}

func TestRedisSlidingWindowAndAttemptCounter(t *testing.T) {
	addr := os.Getenv("REDIS_ADDR")
	if addr == "" {
		addr = "127.0.0.1:16379"
	}
	rdb := redis.NewClient(&redis.Options{Addr: addr, DB: 14, DialTimeout: 500 * time.Millisecond})
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	if err := rdb.Ping(ctx).Err(); err != nil {
		_ = rdb.Close()
		t.Skipf("redis not reachable at %s: %v", addr, err)
	}
	t.Cleanup(func() {
		_ = rdb.FlushDB(context.Background()).Err()
		_ = rdb.Close()
	})

	l := New(rdb, "rl_test_"+time.Now().Format("150405.000"))
	for i := range 3 {
		d := l.AllowSlidingWindow(context.Background(), "login", "ip1", 3, 5*time.Second)
		if !d.Allowed {
			t.Fatalf("request %d should be allowed", i)
		}
	}
	blocked := l.AllowSlidingWindow(context.Background(), "login", "ip1", 3, 5*time.Second)
	if blocked.Allowed {
		t.Fatalf("4th request should be rate limited")
	}

	if n := l.IncrWithTTL(context.Background(), "otp:fail:1", 5*time.Second); n != 1 {
		t.Fatalf("expected counter=1, got %d", n)
	}
	if n := l.IncrWithTTL(context.Background(), "otp:fail:1", 5*time.Second); n != 2 {
		t.Fatalf("expected counter=2, got %d", n)
	}
}
