package skincarecabinet_test

import (
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/contract"
	"mojing-backend/internal/skincarecabinet"
	"mojing-backend/internal/upstream"
)

func TestMatchesRecording(t *testing.T) {
	loc, err := time.LoadLocation("Asia/Shanghai")
	if err != nil {
		t.Fatal(err)
	}
	contract.Replay(t, contract.SkincareCabinet, func(api *gin.RouterGroup, _ *pgxpool.Pool, stubs contract.Stubs) {
		vault := upstream.New("skin_vault", "SKIN_VAULT", stubs.UpstreamURL, 5*time.Second, nil)
		diary := upstream.New("skin_diary", "SKIN_DIARY", stubs.UpstreamURL, 5*time.Second, nil)
		skincarecabinet.NewWithRecognizeBase(vault, diary, loc, stubs.UpstreamURL).Register(api)
	})
}
