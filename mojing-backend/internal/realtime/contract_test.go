package realtime_test

import (
	"encoding/json"
	"net/http"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/config"
	"mojing-backend/internal/pgtest"
	"mojing-backend/internal/realtime"
)

func TestRealtimeTokenContract(t *testing.T) {
	uid := pgtest.NewUUID()
	r := pgtest.NewRouter(uid, func(api *gin.RouterGroup) {
		realtime.New(config.Centrifuge{TokenHMACSecretKey: "test-hmac-secret"}).Register(api)
	})

	w := pgtest.DoJSON(r, http.MethodPost, "/api/mojing/realtime/token", `{}`, uid)
	if w.Code != http.StatusOK {
		t.Fatalf("expected 200 for realtime token, got %d body=%s", w.Code, w.Body.String())
	}
	var resp struct {
		Code int `json:"code"`
		Data struct {
			Token string `json:"token"`
		} `json:"data"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &resp); err != nil || resp.Code != 0 || resp.Data.Token == "" {
		t.Fatalf("unexpected token response: %s", w.Body.String())
	}
}
