package chat_test

import (
	"bufio"
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/chat"
	"mojing-backend/internal/config"
	"mojing-backend/internal/device"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/media"
	"mojing-backend/internal/platform"
	"mojing-backend/internal/push"
)

func connectChatTestPG(t *testing.T) *pgxpool.Pool {
	t.Helper()
	if os.Getenv("DATABASE_URL") == "" {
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
			_ = f.Close()
		}
	}
	dsn := strings.TrimSpace(os.Getenv("MOJING_TEST_DATABASE_URL"))
	if dsn == "" {
		dsn = strings.TrimSpace(os.Getenv("DATABASE_URL"))
	}
	if dsn == "" {
		t.Setenv("MOJING_CONFIG_FILE", filepath.Join("..", "..", "config", "local.yaml"))
		pgCfg, err := config.LoadDatabase()
		if err != nil {
			t.Fatalf("load database config: %v", err)
		}
		dsn = pgCfg.URL
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	pool, err := pgxpool.New(ctx, dsn)
	if err != nil {
		t.Fatalf("connect pg: %v", err)
	}
	if err := pool.Ping(ctx); err != nil {
		pool.Close()
		t.Fatalf("ping pg: %v", err)
	}
	t.Cleanup(pool.Close)
	return pool
}

func TestHardwareSegmentsProjectsBackendMediaAssetsWithUUIDv7Trace(t *testing.T) {
	pool := connectChatTestPG(t)
	ctx := context.Background()

	userID := platform.NewUUIDv7()
	mediaAssetID := platform.NewUUIDv7()
	deviceCode := "hwdev_" + strings.ReplaceAll(platform.NewUUIDv7(), "-", "")[:10]
	sessionID := "main:" + deviceCode
	msgUserID := "msg_u_" + strings.ReplaceAll(platform.NewUUIDv7(), "-", "")[:12]
	msgAsstID := "msg_a_" + strings.ReplaceAll(platform.NewUUIDv7(), "-", "")[:12]
	mediaJobID := strings.ReplaceAll(platform.NewUUIDv7(), "-", "")

	t.Cleanup(func() {
		cleanCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_, _ = pool.Exec(cleanCtx, `delete from backend.media_assets where id = $1::uuid or media_id = $2`, mediaAssetID, mediaJobID)
		_, _ = pool.Exec(cleanCtx, `delete from agent.agent_messages where session_id = $1`, sessionID)
		_, _ = pool.Exec(cleanCtx, `delete from agent.agent_sessions where session_id = $1`, sessionID)
		_, _ = pool.Exec(cleanCtx, `delete from backend.users where id = $1::uuid`, userID)
	})

	if _, err := pool.Exec(ctx, `
		insert into backend.users (id, nickname)
		values ($1::uuid, 'hw_segment_pg_user')
		on conflict (id) do nothing
	`, userID); err != nil {
		t.Fatalf("seed user: %v", err)
	}

	baseTime := time.Now().UTC().Add(-10 * time.Minute).Truncate(time.Second)
	if _, err := pool.Exec(ctx, `
		insert into agent.agent_sessions (session_id, user_id, tenant_key, session_type, created_at, updated_at, deleted)
		values ($1, $2, $2, 'main', $3, $3, false)
	`, sessionID, userID, baseTime); err != nil {
		t.Fatalf("seed agent_sessions: %v", err)
	}

	if _, err := pool.Exec(ctx, `
		insert into agent.agent_messages
			(message_id, session_id, user_id, tenant_key, seq, role, message_type, text_content, visible_to_user, owner_user_id, created_at, deleted)
		values
			($1, $3, $4, $4, 1, 'user', 'voice', '魔镜帮我拍张照看看脸颊', true, $5::uuid, $6, false),
			($2, $3, $4, $4, 2, 'assistant', 'text', '好的，已为您拍下照片并开始测肤分析', true, $5::uuid, $7, false)
	`, msgUserID, msgAsstID, sessionID, userID, userID, baseTime, baseTime.Add(20*time.Second)); err != nil {
		t.Fatalf("seed agent_messages: %v", err)
	}

	if _, err := pool.Exec(ctx, `
		insert into backend.media_assets
			(id, user_id, owner_user_id, source_type, media_type, object_key, media_url,
			 upload_status, media_id, tenant_key, session_id, message_id, media_kind,
			 latest_analysis_status, created_at, updated_at, deleted)
		values
			($1::uuid, $2::uuid, $2::uuid, 'agent_chat', 'image', 'photos/hw_face.jpg', 'https://cdn.example.com/hw_face.jpg',
			 'uploaded', $3, $7, $4, $5, 'selfie',
			 'succeeded', $6, $6, false)
	`, mediaAssetID, userID, mediaJobID, sessionID, msgUserID, baseTime.Add(10*time.Second), userID); err != nil {
		t.Fatalf("seed backend.media_assets: %v", err)
	}

	gin.SetMode(gin.TestMode)
	engine, groups := httpx.NewEngine(httpx.Deps{
		Logger: slog.New(slog.DiscardHandler),
		DB:     pool,
	})
	api := groups.API.Group("/mojing")
	api.Use(func(c *gin.Context) {
		c.Set("auth.user", auth.User{UserID: userID, Platform: "miniprogram"})
		c.Next()
	})
	chat.New(
		pool,
		device.NewHandler(pool),
		media.NewHandler(pool, config.Config{}),
		agent.NewIngressClient("http://127.0.0.1:9", 5*time.Second),
		&push.LogPublisher{},
		slog.New(slog.DiscardHandler),
	).Register(api)

	req := httptest.NewRequest(http.MethodGet, "/api/mojing/chat/hardware-segments?current_session_id="+sessionID, nil)
	req.Header.Set("X-Trace-Id", "spoofed-client-trace-must-be-ignored")
	rec := httptest.NewRecorder()
	engine.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("unexpected status %d: %s", rec.Code, rec.Body.String())
	}
	respTrace := rec.Header().Get("X-Trace-Id")
	parsedTrace, err := uuid.Parse(respTrace)
	if err != nil || parsedTrace.Version() != 7 {
		t.Fatalf("expected server-minted UUIDv7 X-Trace-Id, got %q (err=%v)", respTrace, err)
	}

	var env struct {
		Code int `json:"code"`
		Data struct {
			Segments    []map[string]any `json:"segments"`
			CurrentTurn []map[string]any `json:"current_turn"`
		} `json:"data"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &env); err != nil {
		t.Fatalf("decode response: %v", err)
	}
	if env.Code != 0 {
		t.Fatalf("expected code=0, got %d (%s)", env.Code, rec.Body.String())
	}
	if len(env.Data.Segments) != 1 {
		t.Fatalf("expected 1 hardware segment, got %d (%s)", len(env.Data.Segments), rec.Body.String())
	}
	foundImageFromMediaAssets := false
	for _, msg := range env.Data.CurrentTurn {
		if msg["message_type"] == "image" && msg["image_url"] == "https://cdn.example.com/hw_face.jpg" {
			foundImageFromMediaAssets = true
		}
	}
	if !foundImageFromMediaAssets {
		t.Fatalf("expected hardware current_turn to include image projected from backend.media_assets, got %+v", env.Data.CurrentTurn)
	}
}
