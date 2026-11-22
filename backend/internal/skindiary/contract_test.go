package skindiary_test

import (
	"log/slog"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/contract"
	"mojing-backend/internal/media"
	"mojing-backend/internal/skindiary"
	"mojing-backend/internal/upstream"
)

func TestMatchesRecording(t *testing.T) {
	contract.Replay(t, contract.SkinDiaries, func(api *gin.RouterGroup, db *pgxpool.Pool, stubs contract.Stubs) {
		diary := upstream.New("skin_diary", "SKIN_DIARY", stubs.UpstreamURL, 5*time.Second, slog.New(slog.DiscardHandler))
		skindiary.New(diary, media.NewStable(db)).Register(api)
	})
}
