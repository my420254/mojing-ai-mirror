package contract

import (
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"os"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/httpx"
)

// Stubs are the loopback addresses of the Agent and external-service stubs.
type Stubs struct {
	AgentURL, UpstreamURL string
}

// Replay seeds m on MOJING_TEST_DATABASE_URL, mounts the module with mount
// on an authenticated /api/mojing group of the real engine, replays the
// recording and fails on every difference.
func Replay(t *testing.T, m Module, mount func(api *gin.RouterGroup, db *pgxpool.Pool, stubs Stubs)) {
	t.Helper()
	dsn := os.Getenv("MOJING_TEST_DATABASE_URL")
	if dsn == "" {
		t.Skip("MOJING_TEST_DATABASE_URL not set")
	}
	ctx := context.Background()
	db, err := pgxpool.New(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(db.Close)
	recorded, err := Load(File("../contract/testdata", m.Name))
	if err != nil {
		t.Fatal(err)
	}
	if err := m.Seed(ctx, db); err != nil {
		t.Fatal(err)
	}
	agentURL, closeAgent := Serve(AgentStub())
	t.Cleanup(closeAgent)
	upstreamURL, closeUpstream := Serve(UpstreamStub())
	t.Cleanup(closeUpstream)

	gin.SetMode(gin.TestMode)
	engine, groups := httpx.NewEngine(httpx.Deps{
		Config: config.Config{HTTP: config.HTTP{RequestTimeout: 10 * time.Second}},
		Logger: slog.New(slog.DiscardHandler),
		DB:     db,
	})
	mount(groups.API.Group("/mojing", auth.NewAuthenticator(db, config.Auth{}, nil).Require(httpx.AppJSON)), db, Stubs{AgentURL: agentURL, UpstreamURL: upstreamURL})
	baseURL, closeAPI := Serve(engine)
	t.Cleanup(closeAPI)

	client := &http.Client{Timeout: 10 * time.Second}
	for _, problem := range Check(m, recorded, func(c Case) (int, json.RawMessage, error) {
		return Do(ctx, client, baseURL, c)
	}) {
		t.Error(problem)
	}
}
