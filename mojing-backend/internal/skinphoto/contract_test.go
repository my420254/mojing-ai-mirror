package skinphoto_test

import (
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/pgtest"
	"mojing-backend/internal/skinphoto"
	"mojing-backend/internal/upstream"
)

func TestSkinPhotoUpstreamContract(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"code":0,"data":{"photos":[]}}`))
	}))
	t.Cleanup(srv.Close)

	uid := pgtest.NewUUID()
	r := pgtest.NewRouter(uid, func(api *gin.RouterGroup) {
		skinphoto.New(upstream.New("skin_photo_processor", "SKIN_PHOTO", srv.URL, 2*time.Second, nil)).Register(api)
	})

	w := pgtest.DoJSON(r, http.MethodPost, "/api/mojing/skin-photos/process", `{"imageUrl":"https://example.com/face.jpg","region":"forehead"}`, uid)
	if w.Code != http.StatusOK {
		t.Fatalf("expected 200 for /skin-photos, got %d body=%s", w.Code, w.Body.String())
	}
}
