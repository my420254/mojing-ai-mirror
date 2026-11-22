package license_test

import (
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/contract"
	"mojing-backend/internal/device"
	"mojing-backend/internal/license"
)

func TestMatchesRecording(t *testing.T) {
	contract.Replay(t, contract.License, func(api *gin.RouterGroup, db *pgxpool.Pool, _ contract.Stubs) {
		devices := device.NewHandler(db)
		license.New(db, devices).Register(api)
	})
}
