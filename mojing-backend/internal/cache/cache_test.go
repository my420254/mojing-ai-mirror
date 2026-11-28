package cache

import (
	"context"
	"errors"
	"os"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"
)

func TestNamespaceFromDSN(t *testing.T) {
	a := NamespaceFromDSN("postgres://user:pass@127.0.0.1:15432/mojing_dev?sslmode=disable")
	b := NamespaceFromDSN("postgres://user:pass@127.0.0.1:15432/mojing_e2e_1?sslmode=disable")
	if a == "" || b == "" || a == b {
		t.Fatalf("expected distinct non-empty namespaces, got %q and %q", a, b)
	}
	if got := NamespaceFromDSN(""); got != "default" {
		t.Fatalf("expected default namespace, got %q", got)
	}
}

func TestGetOrLoadJSONSingleflightWithoutRedis(t *testing.T) {
	store := New(nil, "test")
	var calls atomic.Int32
	loader := func(ctx context.Context) (map[string]string, error) {
		calls.Add(1)
		time.Sleep(30 * time.Millisecond)
		return map[string]string{"ok": "yes"}, nil
	}
	var wg sync.WaitGroup
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			got, err := GetOrLoadJSON(context.Background(), store, "test_sf", "k1",
				time.Minute, 5*time.Second, loader, nil, nil)
			if err != nil || got["ok"] != "yes" {
				t.Errorf("unexpected result: %+v err=%v", got, err)
			}
		}()
	}
	wg.Wait()
	if calls.Load() != 1 {
		t.Fatalf("expected singleflight to coalesce 8 misses into 1 load, got %d", calls.Load())
	}
}

func testRedisClient(t *testing.T) *redis.Client {
	t.Helper()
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
	return rdb
}

func TestRedisCacheAsideNullSentinelAndLock(t *testing.T) {
	rdb := testRedisClient(t)
	ctx := context.Background()
	store := New(rdb, "unit_"+time.Now().Format("150405.000"))

	errNotFound := errors.New("not found")
	var missCalls atomic.Int32
	for i := range 2 {
		_, err := GetOrLoadJSON(ctx, store, "probe", "missing:1", time.Minute, 5*time.Second,
			func(context.Context) (string, error) {
				missCalls.Add(1)
				return "", errNotFound
			},
			func(err error) bool { return errors.Is(err, errNotFound) },
			func() error { return errNotFound },
		)
		if !errors.Is(err, errNotFound) {
			t.Fatalf("iter %d expected errNotFound, got %v", i, err)
		}
	}
	if missCalls.Load() != 1 {
		t.Fatalf("expected null sentinel to absorb second lookup, loader called %d times", missCalls.Load())
	}

	release1, acquired, err := store.ObtainLock(ctx, "bind", "dev-1", 2*time.Second)
	if err != nil || !acquired {
		t.Fatalf("expected first lock acquired, got acquired=%v err=%v", acquired, err)
	}
	defer release1()
}
