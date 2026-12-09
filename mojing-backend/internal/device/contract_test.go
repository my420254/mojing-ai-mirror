package device_test

import (
	"encoding/json"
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
	var env struct {
		Code int `json:"code"`
		Data any `json:"data"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &env); err != nil {
		t.Fatalf("invalid JSON envelope: %v body=%s", err, w.Body.String())
	}
	if env.Code != 0 {
		t.Fatalf("expected business code=0 for GET /devices/my, got %d body=%s", env.Code, w.Body.String())
	}
}
