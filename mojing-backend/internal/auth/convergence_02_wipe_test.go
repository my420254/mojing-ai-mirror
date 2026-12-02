package auth_test

import (
	"bufio"
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/redis/go-redis/v9"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/cache"
	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
)

type spyTOSStore struct {
	deletedKeys []string
}

func (s *spyTOSStore) Delete(_ context.Context, key string) error {
	s.deletedKeys = append(s.deletedKeys, key)
	return nil
}

func connectRealPGAndRedis(t *testing.T) (*pgxpool.Pool, *redis.Client) {
	t.Helper()
	if os.Getenv("DATABASE_URL") == "" || os.Getenv("REDIS_ADDR") == "" {
		if f, err := os.Open(filepath.Join("..", "..", ".env")); err == nil {
			sc := bufio.NewScanner(f)
			for sc.Scan() {
				line := strings.TrimSpace(sc.Text())
				if line == "" || strings.HasPrefix(line, "#") {
					continue
				}
				k, v, ok := strings.Cut(line, "=")
				if !ok {
					continue
				}
				k = strings.TrimSpace(k)
				v = strings.Trim(strings.TrimSpace(v), `"'`)
				if os.Getenv(k) == "" {
					t.Setenv(k, v)
				}
			}
			if closeErr := f.Close(); closeErr != nil {
				t.Logf("close .env: %v", closeErr)
			}
		}
	}
	dsn := strings.TrimSpace(os.Getenv("MOJING_TEST_DATABASE_URL"))
	if dsn == "" {
		dsn = strings.TrimSpace(os.Getenv("DATABASE_URL"))
	}
	if dsn == "" {
		t.Setenv("MOJING_CONFIG_FILE", filepath.Join("..", "..", "config", "local.yaml"))
		pgCfg, cfgErr := config.LoadDatabase()
		if cfgErr != nil {
			t.Fatalf("resolve postgres DSN: %v", cfgErr)
		}
		dsn = pgCfg.URL
	}
	redisAddr := strings.TrimSpace(os.Getenv("REDIS_ADDR"))
	if redisAddr == "" {
		redisAddr = "127.0.0.1:6379"
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	pool, err := pgxpool.New(ctx, dsn)
	if err != nil {
		t.Fatalf("connect postgres: %v", err)
	}
	if err := pool.Ping(ctx); err != nil {
		pool.Close()
		t.Fatalf("ping postgres: %v", err)
	}
	rdb := redis.NewClient(&redis.Options{Addr: redisAddr})
	if err := rdb.Ping(ctx).Err(); err != nil {
		if closeErr := rdb.Close(); closeErr != nil {
			t.Logf("close redis after ping failure: %v", closeErr)
		}
		pool.Close()
		t.Fatalf("ping redis: %v", err)
	}
	t.Cleanup(func() {
		if closeErr := rdb.Close(); closeErr != nil {
			t.Logf("close redis: %v", closeErr)
		}
		pool.Close()
	})
	return pool, rdb
}

func TestPurgeUserKeysPreservesNeighborUsersAndPropagatesRedisErrors(t *testing.T) {
	_, rdb := connectRealPGAndRedis(t)
	ctx := context.Background()
	ns := "test_purge_" + uuid.NewString()[:8]
	store := cache.New(rdb, ns)

	targetKeys := []string{
		store.Key("auth:user:user_1"),
		store.Key("user_notify:user_1"),
		store.Key("lock:profile:user_1:sub"),
	}
	neighborKeys := []string{
		store.Key("auth:user:user_10"),
		store.Key("auth:user:user_12"),
		store.Key("user_notify:user_10"),
		"other_ns:auth:user:user_1",
	}
	t.Cleanup(func() {
		all := append(slices.Clone(targetKeys), neighborKeys...)
		if err := rdb.Del(context.Background(), all...).Err(); err != nil {
			t.Logf("cleanup redis keys: %v", err)
		}
	})

	for _, k := range append(slices.Clone(targetKeys), neighborKeys...) {
		if err := rdb.Set(ctx, k, "1", time.Minute).Err(); err != nil {
			t.Fatalf("seed redis key %s: %v", k, err)
		}
	}

	deleted, err := store.PurgeUserKeys(ctx, "user_1")
	if err != nil {
		t.Fatalf("PurgeUserKeys returned error: %v", err)
	}
	if deleted != len(targetKeys) {
		t.Fatalf("deleted = %d, want %d", deleted, len(targetKeys))
	}
	for _, k := range targetKeys {
		exists, exErr := rdb.Exists(ctx, k).Result()
		if exErr != nil {
			t.Fatalf("exists %s: %v", k, exErr)
		}
		if exists != 0 {
			t.Fatalf("expected target key %s deleted, still exists", k)
		}
	}
	for _, k := range neighborKeys {
		exists, exErr := rdb.Exists(ctx, k).Result()
		if exErr != nil {
			t.Fatalf("exists %s: %v", k, exErr)
		}
		if exists != 1 {
			t.Fatalf("neighbor key %s WAS WRONGLY DELETED by PurgeUserKeys(user_1)!", k)
		}
	}

	// Closed Redis client MUST return non-nil error rather than swallowing
	deadRdb := redis.NewClient(&redis.Options{Addr: "127.0.0.1:1", DialTimeout: 50 * time.Millisecond})
	defer func() {
		if closeErr := deadRdb.Close(); closeErr != nil {
			t.Logf("close dead redis: %v", closeErr)
		}
	}()
	deadStore := cache.New(deadRdb, ns)
	if _, deadErr := deadStore.PurgeUserKeys(ctx, "user_1"); deadErr == nil {
		t.Fatalf("expected PurgeUserKeys to return error when Redis is unreachable, got nil")
	}
}

func TestCancelAccountRealPostgresRedisTOSAndAgentWipeEndToEnd(t *testing.T) {
	pool, rdb := connectRealPGAndRedis(t)
	ctx := context.Background()

	var wipedUser, seenTrace, seenAuth string
	agentSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/internal/agent/privacy/wipe" {
			http.NotFound(w, r)
			return
		}
		seenTrace = r.Header.Get("X-Trace-Id")
		seenAuth = r.Header.Get("Authorization")
		var body map[string]any
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Errorf("decode agent wipe body: %v", err)
		}
		if uid, ok := body["user_id"].(string); ok {
			wipedUser = uid
		}
		w.Header().Set("Content-Type", "application/json")
		if _, err := w.Write([]byte(`{"ok":true}`)); err != nil {
			t.Errorf("write agent wipe response: %v", err)
		}
	}))
	defer agentSrv.Close()

	userID := uuid.NewString()
	neighborID := uuid.NewString()
	identityID := uuid.NewString()
	tokenID := uuid.NewString()
	assetID := uuid.NewString()
	sessionID := "sess_wipe_" + uuid.NewString()[:8]
	msgID := "msg_wipe_" + uuid.NewString()[:8]
	productID := uuid.NewString()
	tosKey := "uploads/" + userID + "/allergy_sheet.jpg"
	ns := "test_wipe_e2e_" + uuid.NewString()[:8]
	cacheStore := cache.New(rdb, ns)

	neighborRedisKey := cacheStore.Key("auth:user:" + neighborID)
	targetRedisKey := cacheStore.Key("auth:user:" + userID)
	targetNotifyKey := cacheStore.Key("user_notify:" + userID)

	t.Cleanup(func() {
		cctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if delErr := rdb.Del(cctx, neighborRedisKey, targetRedisKey, targetNotifyKey).Err(); delErr != nil {
			t.Logf("cleanup redis keys: %v", delErr)
		}
		for _, stmt := range []string{
			`delete from backend.chat_messages where user_id = $1::uuid`,
			`delete from backend.chat_sessions where user_id = $1::uuid`,
			`delete from backend.skincare_cabinet_products where user_id = $1::uuid`,
			`delete from backend.media_assets where user_id = $1::uuid`,
			`delete from backend.auth_tokens where user_id = $1::uuid`,
			`delete from backend.auth_identities where user_id = $1::uuid`,
			`delete from backend.users where id = $1::uuid`,
		} {
			if _, cleanupErr := pool.Exec(cctx, stmt, userID); cleanupErr != nil {
				t.Logf("cleanup pg (%s): %v", stmt, cleanupErr)
			}
		}
	})

	if _, err := pool.Exec(ctx, `insert into backend.users (id, nickname) values ($1::uuid, 'wipe-target')`, userID); err != nil {
		t.Fatalf("insert user: %v", err)
	}
	if _, err := pool.Exec(ctx, `
		insert into backend.auth_identities (id, user_id, provider, identity_type, subject)
		values ($1::uuid, $2::uuid, 'local', 'username', $3)
	`, identityID, userID, "wipe_"+userID[:8]); err != nil {
		t.Fatalf("insert identity: %v", err)
	}
	accessHash := auth.HashSecret("tok_" + userID)
	if _, err := pool.Exec(ctx, `
		insert into backend.auth_tokens (id, user_id, identity_id, access_token_hash, refresh_token_hash, access_expires_at, refresh_expires_at)
		values ($1::uuid, $2::uuid, $3::uuid, $4, $5, now() + interval '1 hour', now() + interval '1 day')
	`, tokenID, userID, identityID, accessHash, auth.HashSecret("ref_"+userID)); err != nil {
		t.Fatalf("insert auth_token: %v", err)
	}
	if _, err := pool.Exec(ctx, `
		insert into backend.media_assets (id, user_id, source_type, media_type, object_key, mime_type, upload_status)
		values ($1::uuid, $2::uuid, 'app_upload', 'image', $3, 'image/jpeg', 'uploaded')
	`, assetID, userID, tosKey); err != nil {
		t.Fatalf("insert media_asset: %v", err)
	}
	if _, err := pool.Exec(ctx, `
		insert into backend.skincare_cabinet_products (product_id, user_id, brand, product_name, category, usage_status)
		values ($1, $2::uuid, 'CeraVe', 'PM乳', '乳液', 'using')
	`, "prod_"+productID[:8], userID); err != nil {
		t.Fatalf("insert cabinet product: %v", err)
	}
	if _, err := pool.Exec(ctx, `
		insert into backend.chat_sessions (id, session_id, user_id, session_type, title)
		values ($1::uuid, $2, $3::uuid, 'app_chat', '测试会话')
	`, uuid.NewString(), sessionID, userID); err != nil {
		t.Fatalf("insert chat_session: %v", err)
	}
	if _, err := pool.Exec(ctx, `
		insert into backend.chat_messages (id, message_id, session_id, user_id, sender_type, message_type, content)
		values ($1::uuid, $2, $3, $4::uuid, 'user', 'text', '帮我删掉所有隐私记录')
	`, uuid.NewString(), msgID, sessionID, userID); err != nil {
		t.Fatalf("insert chat_message: %v", err)
	}
	for _, k := range []string{neighborRedisKey, targetRedisKey, targetNotifyKey} {
		if err := rdb.Set(ctx, k, `{"ok":1}`, time.Minute).Err(); err != nil {
			t.Fatalf("seed redis %s: %v", k, err)
		}
	}

	tosSpy := &spyTOSStore{}
	gin.SetMode(gin.TestMode)
	r := gin.New()
	r.Use(httpx.Trace(slog.Default()))
	r.Use(func(c *gin.Context) {
		c.Set("auth.user", auth.User{
			TokenID:  tokenID,
			UserID:   userID,
			Platform: "miniprogram",
		})
		c.Next()
	})
	authn := auth.NewAuthenticator(pool, config.Auth{}, nil).
		WithInfra(cacheStore, nil).
		WithAgentWiper(agent.NewClient(agentSrv.URL, "wipe-tok-02")).
		WithTOSStore(tosSpy)
	api := r.Group("/api/mojing")
	authn.RegisterProtected(api)

	req := httptest.NewRequest(http.MethodPost, "/api/mojing/user/cancel", strings.NewReader(`{}`))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Trace-Id", "trace-cancel-real-03")
	rec := httptest.NewRecorder()
	r.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("cancelAccount status = %d, want 200; body=%s", rec.Code, rec.Body.String())
	}
	var resp map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
		t.Fatalf("decode cancel response: %v", err)
	}
	if resp["code"] != float64(0) {
		t.Fatalf("expected envelope code=0, got %+v", resp)
	}
	if wipedUser != userID {
		t.Fatalf("agentWiper user_id = %q, want %q", wipedUser, userID)
	}
	echoedTrace := rec.Header().Get("X-Trace-Id")
	parsedTrace, traceErr := uuid.Parse(seenTrace)
	if traceErr != nil || parsedTrace.Version() != 7 || seenTrace == "trace-cancel-real-03" || seenTrace != echoedTrace || seenAuth != "Bearer wipe-tok-02" {
		t.Fatalf("agentWiper headers mismatch: seenTrace=%q echoed=%q err=%v auth=%q", seenTrace, echoedTrace, traceErr, seenAuth)
	}
	if !slices.Contains(tosSpy.deletedKeys, tosKey) {
		t.Fatalf("expected TOS object %q deleted, got %v", tosKey, tosSpy.deletedKeys)
	}

	// Verify 0 rows remain in PostgreSQL across all user tables
	tables := []struct {
		name  string
		query string
	}{
		{"users", `select count(*) from backend.users where id = $1::uuid`},
		{"media_assets", `select count(*) from backend.media_assets where user_id = $1::uuid`},
		{"skincare_cabinet_products", `select count(*) from backend.skincare_cabinet_products where user_id = $1::uuid`},
		{"chat_sessions", `select count(*) from backend.chat_sessions where user_id = $1::uuid`},
		{"chat_messages", `select count(*) from backend.chat_messages where user_id = $1::uuid`},
		{"auth_tokens", `select count(*) from backend.auth_tokens where user_id = $1::uuid`},
	}
	for _, tbl := range tables {
		var n int
		if err := pool.QueryRow(ctx, tbl.query, userID).Scan(&n); err != nil {
			t.Fatalf("count %s: %v", tbl.name, err)
		}
		if n != 0 {
			t.Fatalf("expected 0 rows in %s after cancelAccount, got %d", tbl.name, n)
		}
	}

	// Verify target Redis keys are 0 while neighbor Redis key is still 1
	for _, tk := range []string{targetRedisKey, targetNotifyKey} {
		exists, err := rdb.Exists(ctx, tk).Result()
		if err != nil {
			t.Fatalf("exists %s: %v", tk, err)
		}
		if exists != 0 {
			t.Fatalf("expected target redis key %s wiped, got exists=%d", tk, exists)
		}
	}
	neighborExists, err := rdb.Exists(ctx, neighborRedisKey).Result()
	if err != nil {
		t.Fatalf("exists neighbor: %v", err)
	}
	if neighborExists != 1 {
		t.Fatalf("expected neighbor redis key untouched, got exists=%d", neighborExists)
	}

	// Verify cancelAccount propagates Redis failure honestly instead of returning cancelled=true
	failUserID := uuid.NewString()
	if _, err := pool.Exec(ctx, `insert into backend.users (id, nickname) values ($1::uuid, 'wipe-redis-fail')`, failUserID); err != nil {
		t.Fatalf("insert failUserID: %v", err)
	}
	t.Cleanup(func() {
		if _, cleanupErr := pool.Exec(context.Background(), `delete from backend.users where id = $1::uuid`, failUserID); cleanupErr != nil {
			t.Logf("cleanup failUserID: %v", cleanupErr)
		}
	})
	deadRdb := redis.NewClient(&redis.Options{Addr: "127.0.0.1:1", DialTimeout: 50 * time.Millisecond})
	defer func() {
		if closeErr := deadRdb.Close(); closeErr != nil {
			t.Logf("close deadRdb: %v", closeErr)
		}
	}()
	failRouter := gin.New()
	failRouter.Use(httpx.Trace(slog.Default()))
	failRouter.Use(func(c *gin.Context) {
		c.Set("auth.user", auth.User{TokenID: "tok-fail", UserID: failUserID, Platform: "miniprogram"})
		c.Next()
	})
	failAuthn := auth.NewAuthenticator(pool, config.Auth{}, nil).
		WithInfra(cache.New(deadRdb, ns), nil)
	failAuthn.RegisterProtected(failRouter.Group("/api/mojing"))

	failReq := httptest.NewRequest(http.MethodPost, "/api/mojing/user/cancel", strings.NewReader(`{}`))
	failRec := httptest.NewRecorder()
	failRouter.ServeHTTP(failRec, failReq)
	var failResp map[string]any
	if err := json.Unmarshal(failRec.Body.Bytes(), &failResp); err != nil {
		t.Fatalf("decode failResp: %v", err)
	}
	if failResp["code"] == float64(0) {
		t.Fatalf("expected non-zero error code when Redis fails during cancelAccount, got %+v", failResp)
	}
}
