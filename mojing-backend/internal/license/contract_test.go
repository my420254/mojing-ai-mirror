package license_test

import (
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
	if w.Code != http.StatusOK && w.Code != http.StatusNotFound {
		t.Fatalf("unexpected status for license status: %d body=%s", w.Code, w.Body.String())
	}
}
