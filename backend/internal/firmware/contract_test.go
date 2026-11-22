package firmware_test

import (
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/config"
	"mojing-backend/internal/contract"
	"mojing-backend/internal/device"
	"mojing-backend/internal/firmware"
)

func TestMatchesRecording(t *testing.T) {
	contract.Replay(t, contract.Firmware, func(api *gin.RouterGroup, db *pgxpool.Pool, _ contract.Stubs) {
		firmware.New(db, device.NewHandler(db), config.Config{}).Register(api)
	})
}
