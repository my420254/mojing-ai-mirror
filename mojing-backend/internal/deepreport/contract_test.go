package deepreport_test

import (
	"encoding/json"
	"log/slog"
	"net/http"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/deepreport"
	"mojing-backend/internal/media"
	"mojing-backend/internal/pgtest"
)

func TestDeepReportRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	userA := pgtest.SeedUser(t, pool)
	userB := pgtest.SeedUser(t, pool)
	reportID := "dr_" + pgtest.NewUUID()
	taskID := "task_" + pgtest.NewUUID()
	t.Cleanup(func() {
		_, _ = pool.Exec(t.Context(), `DELETE FROM backend.deep_reports WHERE report_id = $1`, reportID)
	})

	if _, err := pool.Exec(t.Context(), `
		INSERT INTO backend.deep_reports (
			report_id, user_id, task_id, title, summary, content_markdown, read_status, payload_json, deleted
		) VALUES (
			$1, $2::uuid, $3, '屏障修护深度报告', '减少过度清洁', '# 正文', 0,
			'{"reportId":"`+reportID+`","title":"屏障修护深度报告","summary":"减少过度清洁"}'::jsonb,
			FALSE
		)
	`, reportID, userA, taskID); err != nil {
		t.Fatalf("seed deep_report: %v", err)
	}

	r := pgtest.NewRouter(userA, func(api *gin.RouterGroup) {
		deepreport.New(nil, nil, media.NewStable(pool), "", slog.New(slog.DiscardHandler)).WithStore(pool).Register(api)
	})

	wList := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/deep-reports", "", userA)
	if wList.Code != http.StatusOK {
		t.Fatalf("list status=%d body=%s", wList.Code, wList.Body.String())
	}
	wDetail := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/deep-reports/"+reportID, "", userA)
	if wDetail.Code != http.StatusOK {
		t.Fatalf("detail status=%d body=%s", wDetail.Code, wDetail.Body.String())
	}
	wCross := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/deep-reports/"+reportID, "", userB)
	var errResp struct {
		Code int `json:"code"`
	}
	if err := json.Unmarshal(wCross.Body.Bytes(), &errResp); err != nil || errResp.Code == 0 {
		t.Fatalf("cross-tenant detail should fail: %s", wCross.Body.String())
	}
}
