package media_test

import (
	"net/http"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/config"
	"mojing-backend/internal/media"
	"mojing-backend/internal/pgtest"
)

func TestMediaRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	uid := pgtest.SeedUser(t, pool)

	r := pgtest.NewRouter(uid, func(api *gin.RouterGroup) {
		media.NewHandler(pool, config.Config{}).Register(api)
	})

	w := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/media/assets/non-existent", "", uid)
	if w.Code != http.StatusOK && w.Code != http.StatusNotFound {
		t.Fatalf("unexpected status %d body=%s", w.Code, w.Body.String())
	}
}
