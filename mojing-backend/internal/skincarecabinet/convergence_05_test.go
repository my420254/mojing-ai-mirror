package skincarecabinet

import (
	"bytes"
	"encoding/json"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"net/textproto"
	"sync/atomic"
	"testing"
	"time"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/upstream"
)

func TestRecognizeProductUsesExternalEngineOnlyNeverCallsAgent(t *testing.T) {
	gin.SetMode(gin.TestMode)
	var agentHits atomic.Int32
	agentSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		agentHits.Add(1)
		http.Error(w, "agent recognize must not be called", http.StatusGone)
	}))
	t.Cleanup(agentSrv.Close)

	var extHits atomic.Int32
	extSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		extHits.Add(1)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"product":{"id":"ext-p-1","brand":"理肤泉","product_name":"B5修复霜","category":"面霜","core_ingredients":["积雪草苷","泛醇"]}}`))
	}))
	t.Cleanup(extSrv.Close)

	h := NewWithRecognizeBase(
		upstream.New("skinvault", "SKINVAULT", extSrv.URL, 2*time.Second, nil),
		upstream.New("diary", "DIARY", extSrv.URL, 2*time.Second, nil),
		time.UTC,
		extSrv.URL,
	).WithAgentBase(agentSrv.URL)

	var body bytes.Buffer
	mw := multipart.NewWriter(&body)
	partHeader := make(textproto.MIMEHeader)
	partHeader.Set("Content-Disposition", `form-data; name="file"; filename="prod.jpg"`)
	partHeader.Set("Content-Type", "image/jpeg")
	part, err := mw.CreatePart(partHeader)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = part.Write([]byte{0xff, 0xd8, 0xff, 0xe0, 0x00, 0x10})
	_ = mw.Close()

	rec := httptest.NewRecorder()
	c, _ := gin.CreateTestContext(rec)
	c.Request = httptest.NewRequest(http.MethodPost, "/skincare-cabinet/recognize", &body)
	c.Request.Header.Set("Content-Type", mw.FormDataContentType())
	c.Set("auth.user", auth.User{UserID: "00000000-0000-0000-0000-000000000001"})
	h.recognizeProduct(c)

	if agentHits.Load() != 0 {
		t.Fatalf("expected 0 hits to /internal/cabinet/recognize, got %d", agentHits.Load())
	}
	if extHits.Load() != 1 {
		t.Fatalf("expected 1 hit to external /api/v2/cabinet/recognize, got %d", extHits.Load())
	}
	var resp struct {
		Code int `json:"code"`
		Data struct {
			ID string `json:"id"`
		} `json:"data"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
		t.Fatal(err)
	}
	if resp.Code != 0 || resp.Data.ID != "ext-p-1" {
		t.Fatalf("unexpected response: %s", rec.Body.String())
	}
}
