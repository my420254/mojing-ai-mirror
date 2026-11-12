package config

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const sample = `
mojing:
  runtime:
    auth:
      agentProjectionTokenRef: "env://TEST_PROJECTION_TOKEN"
    postgres:
      host: "127.0.0.1"
      port: "15432"
      user: "u"
      password: "p@ss"
      database: "Mojing"
      sslMode: "disable"
    redis:
      address: "127.0.0.1:6379"
      db: "2"
`

func TestLoadReadsHotGoFileAndEnvOverrides(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.yaml")
	if err := os.WriteFile(path, []byte(sample), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("MOJING_CONFIG_FILE", path)
	t.Setenv("TEST_PROJECTION_TOKEN", "secret")
	t.Setenv("DATABASE_URL", "")
	t.Setenv("REDIS_ADDR", "")
	t.Setenv("REDIS_DB", "")

	cfg, err := Load()
	if err != nil {
		t.Fatalf("Load: %v", err)
	}
	if !strings.Contains(cfg.Postgres.URL, "127.0.0.1:15432/Mojing") || !strings.Contains(cfg.Postgres.URL, "p%40ss") {
		t.Fatalf("postgres url = %s", cfg.Postgres.URL)
	}
	if cfg.Redis.Addr != "127.0.0.1:6379" || cfg.Redis.DB != 2 {
		t.Fatalf("redis = %+v", cfg.Redis)
	}
	if cfg.Auth.AgentProjectionToken != "secret" {
		t.Fatal("projection token not resolved from env ref")
	}

	t.Setenv("REDIS_ADDR", "10.0.0.1:6379")
	cfg, err = Load()
	if err != nil || cfg.Redis.Addr != "10.0.0.1:6379" {
		t.Fatalf("env override: %+v %v", cfg.Redis, err)
	}
}

func TestLoadFailsClosedWithoutProjectionToken(t *testing.T) {
	path := filepath.Join(t.TempDir(), "config.yaml")
	if err := os.WriteFile(path, []byte(sample), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("MOJING_CONFIG_FILE", path)
	t.Setenv("TEST_PROJECTION_TOKEN", "")
	if _, err := Load(); err == nil || !strings.Contains(err.Error(), "MOJING_AGENT_PROJECTION_TOKEN") {
		t.Fatalf("Load error = %v", err)
	}
}
