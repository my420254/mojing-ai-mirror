package media_test

import (
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/config"
	"mojing-backend/internal/contract"
	"mojing-backend/internal/media"
)

func TestMatchesRecording(t *testing.T) {
	contract.Replay(t, contract.Media, func(api *gin.RouterGroup, db *pgxpool.Pool, _ contract.Stubs) {
		media.NewHandler(db, config.Config{}).Register(api)
	})
}
