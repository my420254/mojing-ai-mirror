package firmware_test

import (
	"net/http"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/config"
	"mojing-backend/internal/device"
	"mojing-backend/internal/firmware"
	"mojing-backend/internal/pgtest"
)

func TestFirmwareRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	uid := pgtest.SeedUser(t, pool)

	r := pgtest.NewRouter(uid, func(api *gin.RouterGroup) {
		firmware.New(pool, device.NewHandler(pool), config.Config{}).Register(api)
	})

	w := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/devices/00000000-0000-0000-0000-000000000001/firmware/latest", "", uid)
	if w.Code != http.StatusOK && w.Code != http.StatusNotFound {
		t.Fatalf("unexpected status for firmware latest: %d body=%s", w.Code, w.Body.String())
	}
}
