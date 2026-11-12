package tasks_test

import (
	"context"
	"log/slog"
	"net/http"
	"os"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"
	"mojing-backend/internal/agent"
	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/contract"
	"mojing-backend/internal/httpx"
	"mojing-backend/internal/push"
	"mojing-backend/internal/tasks"
)

// TestMatchesHotGoRecording replays every recorded request against this
// package on the same seed and requires the same normalized response.
func TestMatchesHotGoRecording(t *testing.T) {
	url := os.Getenv("MOJING_TEST_DATABASE_URL")
	if url == "" {
		t.Skip("MOJING_TEST_DATABASE_URL not set")
	}
	ctx := context.Background()
	db, err := pgxpool.New(ctx, url)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	recorded, err := contract.Load(contract.File("../contract/testdata", contract.Tasks.Name))
	if err != nil {
		t.Fatal(err)
	}
	if err := contract.Tasks.Seed(ctx, db); err != nil {
		t.Fatal(err)
	}
	agentURL, closeAgent := contract.Serve(contract.AgentStub())
	defer closeAgent()

	loc, err := time.LoadLocation("Asia/Shanghai")
	if err != nil {
		t.Fatal(err)
	}
	gin.SetMode(gin.TestMode)
	logger := slog.New(slog.DiscardHandler)
	publisher := &push.LogPublisher{}
	engine, groups := httpx.NewEngine(httpx.Deps{Config: config.Config{HTTP: config.HTTP{RequestTimeout: 10 * time.Second}}, Logger: logger, DB: db})
	tasks.New(db, auth.NewAuthenticator(db), agent.NewClient(agentURL, "contract-agent-token"), publisher, loc, logger).
		Register(groups.API.Group("/mojing"))
	baseURL, closeAPI := contract.Serve(engine)
	defer closeAPI()

	client := &http.Client{Timeout: 10 * time.Second}
	for _, want := range recorded {
		status, got, err := contract.Do(ctx, client, baseURL, want.Case)
		if err != nil {
			t.Fatalf("%s: %v", want.Name, err)
		}
		norm, err := contract.Normalize(want.Response)
		if err != nil {
			t.Fatalf("%s: recorded response: %v", want.Name, err)
		}
		if status != want.Status || string(got) != string(norm) {
			t.Errorf("%s %s %s\nstatus %d, want %d\n got: %s\nwant: %s", want.Name, want.Method, want.Path, status, want.Status, got, norm)
		}
	}
	var read bool
	if err := db.QueryRow(ctx, `select result_read_at is not null from backend.backend_tasks where task_id = 'ct-completed'`).Scan(&read); err != nil || !read {
		t.Errorf("ct-completed result_read_at not set (err=%v)", err)
	}
	if n := len(publisher.Published()); n != 5 {
		t.Errorf("task.changed published %d times, want 5 (retry x2, dismiss x2, cancel)", n)
	}
}
