package media_test

import (
	"encoding/json"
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
	if w.Code != http.StatusOK {
		t.Fatalf("expected AppJSON HTTP 200 for media asset lookup, got %d body=%s", w.Code, w.Body.String())
	}
	var env struct {
		Code int `json:"code"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &env); err != nil {
		t.Fatalf("invalid JSON envelope: %v body=%s", err, w.Body.String())
	}
	if env.Code == 0 {
		t.Fatalf("expected non-zero business error code for non-existent media asset, got code=0 body=%s", w.Body.String())
	}
}
