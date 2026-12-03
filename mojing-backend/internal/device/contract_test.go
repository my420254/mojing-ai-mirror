package device_test

import (
	"net/http"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/device"
	"mojing-backend/internal/pgtest"
)

func TestDeviceRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	uid := pgtest.SeedUser(t, pool)

	r := pgtest.NewRouter(uid, func(api *gin.RouterGroup) {
		device.NewHandler(pool).RegisterApp(api)
	})

	w := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/devices/my", "", uid)
	if w.Code != http.StatusOK {
		t.Fatalf("expected 200 for GET /devices, got %d body=%s", w.Code, w.Body.String())
	}
}
