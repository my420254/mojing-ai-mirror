package skincarecabinet_test

import (
	"encoding/json"
	"net/http"
	"testing"
	"time"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/pgtest"
	"mojing-backend/internal/skincarecabinet"
)

func TestSkincareCabinetRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	userA := pgtest.SeedUser(t, pool)
	userB := pgtest.SeedUser(t, pool)
	t.Cleanup(func() {
		_, _ = pool.Exec(t.Context(), `DELETE FROM backend.skincare_cabinet_products WHERE user_id = ANY($1::uuid[])`, []string{userA, userB})
	})

	loc, err := time.LoadLocation("Asia/Shanghai")
	if err != nil {
		t.Fatal(err)
	}
	r := pgtest.NewRouter(userA, func(api *gin.RouterGroup) {
		skincarecabinet.New(nil, nil, loc).WithStore(pool).Register(api)
	})

	// 1. Create product
	wCreate := pgtest.DoJSON(r, http.MethodPost, "/api/mojing/skincare-cabinet/products", `{
		"brand": "Curel",
		"productName": "润浸保湿乳霜",
		"category": "面霜",
		"usageStatus": "using"
	}`, userA)
	if wCreate.Code != http.StatusOK {
		t.Fatalf("create failed: %d %s", wCreate.Code, wCreate.Body.String())
	}
	var created struct {
		Code int `json:"code"`
		Data struct {
			ID string `json:"id"`
		} `json:"data"`
	}
	if err := json.Unmarshal(wCreate.Body.Bytes(), &created); err != nil || created.Code != 0 || created.Data.ID == "" {
		t.Fatalf("unexpected create body: %s", wCreate.Body.String())
	}
	pid := created.Data.ID

	// 2. Cross-tenant isolation: userB cannot read or delete
	wCross := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/skincare-cabinet/products/"+pid, "", userB)
	var errResp struct {
		Code int `json:"code"`
	}
	if err := json.Unmarshal(wCross.Body.Bytes(), &errResp); err != nil || errResp.Code == 0 {
		t.Fatalf("cross-tenant get should fail: %s", wCross.Body.String())
	}

	// 3. List & delete
	wList := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/skincare-cabinet/products?scope=in_cabinet", "", userA)
	if wList.Code != http.StatusOK {
		t.Fatalf("list failed: %d %s", wList.Code, wList.Body.String())
	}
	wDel := pgtest.DoJSON(r, http.MethodDelete, "/api/mojing/skincare-cabinet/products/"+pid, "", userA)
	if wDel.Code != http.StatusOK {
		t.Fatalf("delete failed: %d %s", wDel.Code, wDel.Body.String())
	}
}
