package deepreport_test

import (
	"log/slog"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/contract"
	"mojing-backend/internal/deepreport"
	"mojing-backend/internal/media"
	"mojing-backend/internal/upstream"
)

func TestMatchesRecording(t *testing.T) {
	contract.Replay(t, contract.DeepReports, func(api *gin.RouterGroup, db *pgxpool.Pool, stubs contract.Stubs) {
		logger := slog.New(slog.DiscardHandler)
		research := upstream.New("deep_research", "DEEP_RESEARCH", stubs.UpstreamURL, 5*time.Second, logger)
		processor := upstream.New("skin_processor", "SKIN_PROCESSOR", stubs.UpstreamURL, 5*time.Second, logger)
		deepreport.New(research, processor, media.NewStable(db), stubs.AgentURL, logger).Register(api)
	})
}
