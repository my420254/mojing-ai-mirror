package realtime_test

import (
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/config"
	"mojing-backend/internal/contract"
	"mojing-backend/internal/realtime"
)

func TestMatchesRecording(t *testing.T) {
	contract.Replay(t, contract.Realtime, func(api *gin.RouterGroup, _ *pgxpool.Pool, _ contract.Stubs) {
		realtime.New(config.Centrifuge{TokenHMACSecretKey: contract.RealtimeHMAC}).Register(api)
	})
}
