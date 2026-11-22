package device_test

import (
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/contract"
	"mojing-backend/internal/device"
)

func TestMatchesRecording(t *testing.T) {
	contract.Replay(t, contract.Devices, func(api *gin.RouterGroup, db *pgxpool.Pool, _ contract.Stubs) {
		device.NewHandler(db).RegisterApp(api)
	})
}
