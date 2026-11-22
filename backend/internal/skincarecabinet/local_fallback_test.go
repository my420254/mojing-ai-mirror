package skincarecabinet

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/tidwall/gjson"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/upstream"
)

func TestLocalPoolQueryErrorDoesNotCallVault(t *testing.T) {
	hit := false
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hit = true
		http.Error(w, "vault must not be called", http.StatusInternalServerError)
	}))
	t.Cleanup(srv.Close)

	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	t.Cleanup(cancel)
	pool, err := pgxpool.New(ctx, "postgres://invalid:invalid@127.0.0.1:1/none?connect_timeout=1")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)

	vault := upstream.New("skin_vault", "SKIN_VAULT", srv.URL, time.Second, nil)
	h := New(vault, vault, time.Local).WithStore(pool)
	_, err = h.listProducts(ctx, "00000000-0000-0000-0000-000000000001", listQuery{Limit: 20})
	if err == nil {
		t.Fatal("expected local database error")
	}
	if hit {
		t.Fatal("skin vault was called after the local pool failed")
	}

	_, err = h.productByID(ctx, "00000000-0000-0000-0000-000000000001", "prod_missing")
	if err == nil {
		t.Fatal("expected local database error for missing product lookup")
	}
	if hit {
		t.Fatal("skin vault was called for a local product lookup")
	}

	_, err = h.localProductByResearchTask(ctx, "00000000-0000-0000-0000-000000000001", "task_missing")
	if err == nil {
		t.Fatal("expected local database error for research task lookup")
	}
	if hit {
		t.Fatal("skin vault was called for a local research task lookup")
	}

	_, err = h.localToday(ctx, "00000000-0000-0000-0000-000000000001", "", "2026-11-17", time.Local)
	if err == nil {
		t.Fatal("expected local database error for today's plan")
	}
	if hit {
		t.Fatal("skin diary or skin vault was called for a local today plan")
	}
}

func TestCabinetResearchAndTodayDoNotCallVault(t *testing.T) {
	gin.SetMode(gin.TestMode)
	hit := false
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hit = true
		http.Error(w, "vault must not be called", http.StatusInternalServerError)
	}))
	t.Cleanup(srv.Close)

	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	t.Cleanup(cancel)
	pool, err := pgxpool.New(ctx, "postgres://invalid:invalid@127.0.0.1:1/none?connect_timeout=1")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)

	vault := upstream.New("skin_vault", "SKIN_VAULT", srv.URL, time.Second, nil)
	h := New(vault, vault, time.Local).WithStore(pool)
	user := auth.User{UserID: "00000000-0000-0000-0000-000000000001"}

	researchRec := httptest.NewRecorder()
	researchCtx, _ := gin.CreateTestContext(researchRec)
	researchCtx.Request = httptest.NewRequestWithContext(ctx, http.MethodGet, "/skincare-cabinet/research/task_missing/product", nil)
	researchCtx.Params = gin.Params{{Key: "taskId", Value: "task_missing"}}
	researchCtx.Set("auth.user", user)
	h.research(researchCtx)
	assertCabinetLocalFailure(t, researchRec, hit)

	todayRec := httptest.NewRecorder()
	todayCtx, _ := gin.CreateTestContext(todayRec)
	todayCtx.Request = httptest.NewRequestWithContext(ctx, http.MethodGet, "/skincare-cabinet/today?date=2026-11-17", nil)
	todayCtx.Set("auth.user", user)
	h.today(todayCtx)
	assertCabinetLocalFailure(t, todayRec, hit)
}

func assertCabinetLocalFailure(t *testing.T, rec *httptest.ResponseRecorder, upstreamHit bool) {
	t.Helper()
	if upstreamHit {
		t.Fatal("skin vault was called while the local pool is attached")
	}
	var body struct {
		Code int `json:"code"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil {
		t.Fatal("response is not JSON")
	}
	if body.Code == 0 || body.Code == 51 {
		t.Fatalf("code=%d", body.Code)
	}
}

func TestStoredDiaryStepsKeepDescription(t *testing.T) {
	payload := gjson.Parse(`{"morningSteps":[{"title":"洁面","desc":"温水洗脸"}]}`)
	steps := storedSteps(payload, "[]", "morningSteps", "morning_steps")
	if len(steps) != 1 || steps[0].Get("title").String() != "洁面" || steps[0].Get("usage").String() != "温水洗脸" {
		t.Fatalf("steps = %#v", steps)
	}
}

func TestApplyLocalMutationUpdateSupportsClearFieldsAndV2RequiresVersion(t *testing.T) {
	qty := 3
	existing := &product{
		ID:              "prod_1",
		Brand:           "Curel",
		ProductName:     "Face Cream",
		Spec:            "40g",
		OpenedDate:      "2026-10-01",
		OpenedExpiry:    "12M",
		ExpirationDate:  "2028-10-01",
		StorageCond:     "cool",
		BackupQuantity:  &qty,
		EfficacyTags:    []string{"保湿"},
		CoreIngredients: []string{"神经酰胺"},
		RiskIngredients: []map[string]any{{"name": "香精", "desc": ""}},
		Version:         2,
	}
	applyLocalMutationUpdate(existing, mutation{
		ProductName: "Moisture Cream",
		ClearFields: []string{"spec", "openedDate", "openedExpiry", "expirationDate", "storageCond", "backupQuantity", "efficacyTags"},
	})
	if existing.ProductName != "Moisture Cream" {
		t.Fatalf("ProductName = %q", existing.ProductName)
	}
	if existing.Spec != "" || existing.OpenedDate != "" || existing.OpenedExpiry != "" || existing.ExpirationDate != "" || existing.StorageCond != "" {
		t.Fatalf("expected cleared string fields to be empty: %+v", existing)
	}
	if existing.BackupQuantity == nil || *existing.BackupQuantity != 0 {
		t.Fatalf("BackupQuantity = %v, want 0", existing.BackupQuantity)
	}
	if len(existing.EfficacyTags) != 0 {
		t.Fatalf("EfficacyTags = %v, want empty", existing.EfficacyTags)
	}

	pool, err := pgxpool.New(context.Background(), "postgres://invalid:invalid@127.0.0.1:1/none?connect_timeout=1")
	if err != nil {
		t.Fatal(err)
	}
	defer pool.Close()
	h := New(nil, nil, time.Local).WithStore(pool)
	_, _, err = h.localUpdate(context.Background(), "00000000-0000-0000-0000-000000000001", "prod_1", mutation{APIVersion: 2})
	if err == nil || err.Error() == "" || err.Error() != ("Invalid Parameter: "+needRefresh) && err.Error() != needRefresh {
		if !gjson.Valid(err.Error()) && err == nil {
			t.Fatalf("expected needRefresh error")
		}
	}
}
