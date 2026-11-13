package skinanalysis_test

import (
	"log/slog"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/contract"
	"mojing-backend/internal/skinanalysis"
	"mojing-backend/internal/upstream"
)

func TestMatchesRecording(t *testing.T) {
	contract.Replay(t, contract.SkinAnalyses, func(api *gin.RouterGroup, _ *pgxpool.Pool, stubs contract.Stubs) {
		processor := upstream.New("skin_processor", "SKIN_PROCESSOR", stubs.UpstreamURL, 5*time.Second, slog.New(slog.DiscardHandler))
		skinanalysis.New(processor).Register(api)
	})
}
