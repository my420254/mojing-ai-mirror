package behavior_test

import (
	"net/http"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/behavior"
	"mojing-backend/internal/pgtest"
)

func TestBehaviorRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	uid := pgtest.SeedUser(t, pool)

	r := pgtest.NewRouter(uid, func(api *gin.RouterGroup) {
		behavior.Register(api, behavior.NewService(pool))
	})

	w := pgtest.DoJSON(r, http.MethodPost, "/api/mojing/v1/app-events/batch", `{"events":[{"eventName":"page_view","pageName":"home"}]}`, uid)
	if w.Code != http.StatusOK {
		t.Fatalf("expected 200 for behavior batch, got %d body=%s", w.Code, w.Body.String())
	}
}
