package license_test

import (
	"encoding/json"
	"net/http"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/device"
	"mojing-backend/internal/license"
	"mojing-backend/internal/pgtest"
)

func TestLicenseRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	uid := pgtest.SeedUser(t, pool)

	r := pgtest.NewRouter(uid, func(api *gin.RouterGroup) {
		license.New(pool, device.NewHandler(pool)).Register(api)
	})

	w := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/devices/00000000-0000-0000-0000-000000000001/license", "", uid)
	if w.Code != http.StatusOK {
		t.Fatalf("expected AppJSON HTTP 200 for license status, got %d body=%s", w.Code, w.Body.String())
	}
	var env struct {
		Code int `json:"code"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &env); err != nil {
		t.Fatalf("invalid JSON envelope: %v body=%s", err, w.Body.String())
	}
	if env.Code == 0 {
		t.Fatalf("expected non-zero business error code for unbound/non-existent device, got code=0 body=%s", w.Body.String())
	}
}
