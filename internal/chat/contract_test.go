package chat_test

import (
	"log/slog"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/chat"
	"mojing-backend/internal/config"
	"mojing-backend/internal/contract"
	"mojing-backend/internal/device"
	"mojing-backend/internal/media"
	"mojing-backend/internal/push"
)

func TestMatchesRecording(t *testing.T) {
	contract.Replay(t, contract.Chat, func(api *gin.RouterGroup, db *pgxpool.Pool, stubs contract.Stubs) {
		chat.New(
			db,
			device.NewHandler(db),
			media.NewHandler(db, config.Config{}),
			agent.NewIngressClient(stubs.AgentURL, time.Minute),
			&push.LogPublisher{},
			slog.New(slog.DiscardHandler),
		).Register(api)
	})
}
