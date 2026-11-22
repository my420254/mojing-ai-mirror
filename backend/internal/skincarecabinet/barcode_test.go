package skincarecabinet

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/upstream"
)

func newTestBarcodeHandler(t *testing.T, agentServerURL string) *Handler {
	t.Helper()
	// h.serve requires either h.pool or a configured vault upstream; use a local unreachable stub since lookupBarcode uses agentRecognize.
	vaultSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Error(w, "vault should not be called by barcode lookup", http.StatusInternalServerError)
	}))
	t.Cleanup(vaultSrv.Close)
	vault := upstream.New("skin_vault", "SKIN_VAULT", vaultSrv.URL, time.Second, nil)
	return New(vault, vault, time.Local).WithAgentBase(agentServerURL)
}

func performBarcodeRequest(t *testing.T, h *Handler, barcode string) (int, gjson.Result) {
	t.Helper()
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.Use(func(c *gin.Context) {
		c.Set("auth.user", auth.User{UserID: "00000000-0000-0000-0000-000000000001"})
		c.Next()
	})
	h.Register(router.Group(""))
	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodGet, "/skincare-cabinet/barcode/"+barcode, nil)
	router.ServeHTTP(rec, req)
	return rec.Code, gjson.ParseBytes(rec.Body.Bytes())
}

func TestLookupBarcodeFoundHitPreservesEmptyDraftID(t *testing.T) {
	agentSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/internal/cabinet/barcode" || r.Method != http.MethodPost {
			t.Fatalf("unexpected request: %s %s", r.Method, r.URL.Path)
		}
		var reqBody struct {
			UserID  string `json:"user_id"`
			Barcode string `json:"barcode"`
		}
		if err := json.NewDecoder(r.Body).Decode(&reqBody); err != nil {
			t.Fatal(err)
		}
		if reqBody.UserID == "" || reqBody.Barcode != "3337875597357" {
			t.Fatalf("unexpected body: %+v", reqBody)
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{
			"ok": true,
			"found": true,
			"source": "openbeautyfacts",
			"barcode": "3337875597357",
			"product": {
				"id": "",
				"brand": "适乐肤",
				"productName": "神经酰胺修护保湿润肤乳",
				"spec": "473ml",
				"category": "乳液",
				"efficacyTags": ["修护屏障", "保湿舒缓"],
				"coreIngredients": ["神经酰胺", "透明质酸"],
				"riskIngredients": []
			}
		}`))
	}))
	t.Cleanup(agentSrv.Close)

	h := newTestBarcodeHandler(t, agentSrv.URL)
	status, body := performBarcodeRequest(t, h, "3337875597357")
	if status != http.StatusOK {
		t.Fatalf("status=%d body=%s", status, body.Raw)
	}
	if body.Get("code").Int() != 0 {
		t.Fatalf("code=%d body=%s", body.Get("code").Int(), body.Raw)
	}
	if !body.Get("data.found").Bool() {
		t.Fatalf("expected found=true body=%s", body.Raw)
	}
	if got := body.Get("data.product.id").String(); got != "" {
		t.Fatalf("expected empty draft id, got %q", got)
	}
	if got := body.Get("data.product.brand").String(); got != "适乐肤" {
		t.Fatalf("brand=%q", got)
	}
	if got := body.Get("data.product.productName").String(); got != "神经酰胺修护保湿润肤乳" {
		t.Fatalf("productName=%q", got)
	}
}

func TestLookupBarcodeMissReturnsFoundFalse(t *testing.T) {
	agentSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{
			"ok": true,
			"found": false,
			"source": "openbeautyfacts",
			"barcode": "6999999999999",
			"msg": "未在公开条码库查到该商品"
		}`))
	}))
	t.Cleanup(agentSrv.Close)

	h := newTestBarcodeHandler(t, agentSrv.URL)
	status, body := performBarcodeRequest(t, h, "6999999999999")
	if status != http.StatusOK || body.Get("code").Int() != 0 {
		t.Fatalf("status=%d body=%s", status, body.Raw)
	}
	if body.Get("data.found").Bool() {
		t.Fatalf("expected found=false body=%s", body.Raw)
	}
	if body.Get("data.product").Type != gjson.Null {
		t.Fatalf("expected product=null body=%s", body.Raw)
	}
}

func TestLookupBarcodeInvalidFormatAndUpstreamFailure(t *testing.T) {
	agentHit := false
	agentSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		agentHit = true
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusBadGateway)
		_, _ = w.Write([]byte(`{"ok": false, "found": false, "msg": "公开条码库暂时不可用"}`))
	}))
	t.Cleanup(agentSrv.Close)

	h := newTestBarcodeHandler(t, agentSrv.URL)

	// Short barcode should be rejected before calling mojing_agent
	_, badBody := performBarcodeRequest(t, h, "123")
	if badBody.Get("code").Int() == 0 {
		t.Fatalf("expected non-zero error code for invalid barcode, got %s", badBody.Raw)
	}
	if agentHit {
		t.Fatal("invalid barcode must not invoke upstream agent")
	}

	// Upstream 502 must surface error instead of faking found=true
	_, failBody := performBarcodeRequest(t, h, "3337875597357")
	if failBody.Get("code").Int() == 0 {
		t.Fatalf("expected error code on upstream 502, got %s", failBody.Raw)
	}
}
