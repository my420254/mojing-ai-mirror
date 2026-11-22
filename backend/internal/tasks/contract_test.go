package tasks_test

import (
	"log/slog"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/contract"
	"mojing-backend/internal/push"
	"mojing-backend/internal/tasks"
)

func TestMatchesRecording(t *testing.T) {
	loc, err := time.LoadLocation("Asia/Shanghai")
	if err != nil {
		t.Fatal(err)
	}
	contract.Replay(t, contract.Tasks, func(api *gin.RouterGroup, db *pgxpool.Pool, stubs contract.Stubs) {
		tasks.New(db, agent.NewClient(stubs.AgentURL, "contract-agent-token"), &push.LogPublisher{}, loc, slog.New(slog.DiscardHandler)).Register(api)
	})
}
