package skinphoto_test

import (
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"

	"mojing-backend/internal/contract"
	"mojing-backend/internal/skinphoto"
	"mojing-backend/internal/upstream"
)

func TestMatchesRecording(t *testing.T) {
	contract.Replay(t, contract.SkinPhotos, func(api *gin.RouterGroup, _ *pgxpool.Pool, stubs contract.Stubs) {
		client := upstream.New("skin_photo_processor", "SKIN_PHOTO", stubs.UpstreamURL, 5*time.Second, nil)
		skinphoto.New(client).Register(api)
	})
}
