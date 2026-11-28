package media

import (
	"bufio"
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
)

func resolveMediaTestDSN(t *testing.T) string {
	t.Helper()
	for _, k := range []string{"MOJING_TEST_DATABASE_URL", "DATABASE_URL"} {
		if v := strings.TrimSpace(os.Getenv(k)); v != "" {
			return v
		}
	}
	f, err := os.Open(filepath.Join("..", "..", ".env"))
	if err == nil {
		defer func() {
			if closeErr := f.Close(); closeErr != nil {
				t.Logf("close .env: %v", closeErr)
			}
		}()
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
			if k == "DATABASE_URL" && v != "" {
				return v
			}
			if os.Getenv(k) == "" {
				t.Setenv(k, v)
			}
		}
	}
	t.Setenv("MOJING_CONFIG_FILE", filepath.Join("..", "..", "config", "local.yaml"))
	pgCfg, cfgErr := config.LoadDatabase()
	if cfgErr != nil {
		t.Fatalf("resolve postgres DSN for media test: %v", cfgErr)
	}
	return pgCfg.URL
}

func TestImageDownloadTargetAndPublicEndpointSupport(t *testing.T) {
	cases := []struct {
		url      string
		wantKind string
		wantID   string
	}{
		{"https://api.example/media/assets/11111111-1111-1111-1111-111111111111", "asset", "11111111-1111-1111-1111-111111111111"},
		{"http://127.0.0.1:8000/api/mojing/media/assets/22222222-2222-2222-2222-222222222222", "asset", "22222222-2222-2222-2222-222222222222"},
		{"https://api.example/api/mojing/media/captures/cmd_123", "capture", "cmd_123"},
	}
	for _, tc := range cases {
		kind, id, ok := imageDownloadTarget(tc.url)
		if !ok || kind != tc.wantKind || id != tc.wantID {
			t.Fatalf("imageDownloadTarget(%q) = (%q, %q, %v), want (%q, %q, true)", tc.url, kind, id, ok, tc.wantKind, tc.wantID)
		}
	}

	volc := config.VolcTOS{
		Endpoint:       "tos-cn-guangzhou.ivolces.com",
		PublicEndpoint: "https://tos-cn-guangzhou.volces.com",
		PhotoBucket:    "mojing-device-photo",
	}
	key, ok := photoObjectKey(volc, "https://mojing-device-photo.tos-cn-guangzhou.volces.com/photos/u1/selfie.jpg?X-Tos-Signature=expired")
	if !ok || key != "photos/u1/selfie.jpg" {
		t.Fatalf("photoObjectKey(PublicEndpoint) = (%q, %v), want (photos/u1/selfie.jpg, true)", key, ok)
	}
}

func TestRefreshMediaNilDBGuardDoesNotPanic(t *testing.T) {
	h := NewHandler(nil, config.Config{})
	ctx := context.Background()

	if _, err := h.RefreshMedia(ctx, RefreshRequest{ObjectKey: "photos/u1/selfie.jpg", UserID: "u1"}); err == nil {
		t.Fatalf("expected error when h.db is nil on ObjectKey refresh, got nil")
	}
	if _, err := h.RefreshMedia(ctx, RefreshRequest{URL: "https://api.example/api/mojing/media/captures/cmd_1", UserID: "u1"}); err == nil {
		t.Fatalf("expected error when h.db is nil on capture refresh, got nil")
	}
}

func TestCaptureDownloadURLRejectsCrossTenantOwner(t *testing.T) {
	dsn := resolveMediaTestDSN(t)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	pool, err := pgxpool.New(ctx, dsn)
	if err != nil {
		t.Fatalf("connect pg: %v", err)
	}
	t.Cleanup(pool.Close)
	if err := pool.Ping(ctx); err != nil {
		t.Fatalf("ping pg: %v", err)
	}

	ownerA := uuid.NewString()
	attackerB := uuid.NewString()
	deviceID := uuid.NewString()
	cmdUUID := uuid.NewString()
	cmdID := "cmd_sec_" + uuid.NewString()[:8]
	assetID := uuid.NewString()

	t.Cleanup(func() {
		cctx, ccancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer ccancel()
		for _, cleanupSQL := range []struct {
			sql  string
			args []any
		}{
			{`delete from backend.media_assets where id = $1::uuid`, []any{assetID}},
			{`delete from backend.device_commands where id = $1::uuid`, []any{cmdUUID}},
			{`delete from backend.devices where id = $1::uuid`, []any{deviceID}},
			{`delete from backend.users where id in ($1::uuid, $2::uuid)`, []any{ownerA, attackerB}},
		} {
			if _, cleanupErr := pool.Exec(cctx, cleanupSQL.sql, cleanupSQL.args...); cleanupErr != nil {
				t.Logf("cleanup media test (%s): %v", cleanupSQL.sql, cleanupErr)
			}
		}
	})

	if _, err := pool.Exec(ctx, `insert into backend.users (id, nickname) values ($1::uuid, 'owner-a'), ($2::uuid, 'attacker-b')`, ownerA, attackerB); err != nil {
		t.Fatalf("insert users: %v", err)
	}
	devCode := "MJCAP" + uuid.NewString()[:8]
	if _, err := pool.Exec(ctx, `insert into backend.devices (id, device_code, device_sn, device_type, lifecycle_status) values ($1::uuid, $2, $2, 'mojing_mirror', 'activated')`, deviceID, devCode); err != nil {
		t.Fatalf("insert device: %v", err)
	}
	if _, err := pool.Exec(ctx, `
		insert into backend.device_commands (id, command_id, device_id, user_id, source, command_name, status, request_params)
		values ($1::uuid, $2, $3::uuid, $4::uuid, 'test', 'take_photo', 'ack_success', '{}'::jsonb)
	`, cmdUUID, cmdID, deviceID, ownerA); err != nil {
		t.Fatalf("insert device_commands: %v", err)
	}
	if _, err := pool.Exec(ctx, `
		insert into backend.media_assets (id, user_id, device_id, source_command_id, source_type, media_type, object_key, mime_type, upload_status)
		values ($1::uuid, $2::uuid, $3::uuid, $4::uuid, 'hardware_capture', 'image', $5, 'image/jpeg', 'uploaded')
	`, assetID, ownerA, deviceID, cmdUUID, "captures/"+ownerA+"/face.jpg"); err != nil {
		t.Fatalf("insert media_assets: %v", err)
	}

	h := NewHandler(pool, config.Config{})
	_, err = h.RefreshMedia(ctx, RefreshRequest{
		URL:    "http://127.0.0.1:8000/api/mojing/media/captures/" + cmdID,
		UserID: attackerB,
	})
	var appErr *httpx.Error
	if !errors.As(err, &appErr) || appErr.Kind != "Not Authorized" || appErr.Code != "MEDIA_FORBIDDEN" {
		t.Fatalf("expected Not Authorized / MEDIA_FORBIDDEN for cross-user capture refresh, got err=%+v", appErr)
	}
}
