package skinanalysis_test

import (
	"encoding/json"
	"net/http"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/pgtest"
	"mojing-backend/internal/skinanalysis"
)

func TestSkinAnalysisRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	userA := pgtest.SeedUser(t, pool)
	userB := pgtest.SeedUser(t, pool)
	analysisID := "sa_" + pgtest.NewUUID()
	taskID := "task_" + pgtest.NewUUID()
	t.Cleanup(func() {
		_, _ = pool.Exec(t.Context(), `DELETE FROM backend.skin_analyses WHERE analysis_id = $1`, analysisID)
	})

	if _, err := pool.Exec(t.Context(), `
		INSERT INTO backend.skin_analyses (
			analysis_id, user_id, task_id, session_id, message_id,
			overall_score, skin_type, summary, payload_json, deleted
		) VALUES (
			$1, $2::uuid, $3, 'sess-1', 'msg-1',
			85, '混合偏干', '水油基本平衡',
			'{"analysisId":"`+analysisID+`","overallScore":85,"skinType":"混合偏干","summary":"水油基本平衡"}'::jsonb,
			FALSE
		)
	`, analysisID, userA, taskID); err != nil {
		t.Fatalf("seed skin_analysis: %v", err)
	}

	r := pgtest.NewRouter(userA, func(api *gin.RouterGroup) {
		skinanalysis.New(nil).WithStore(pool).Register(api)
	})

	// Owner reads by ID and by task
	wDetail := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/skin-analyses/"+analysisID, "", userA)
	if wDetail.Code != http.StatusOK {
		t.Fatalf("detail status=%d body=%s", wDetail.Code, wDetail.Body.String())
	}
	wTask := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/skin-analyses/by-task/"+taskID, "", userA)
	if wTask.Code != http.StatusOK {
		t.Fatalf("by-task status=%d body=%s", wTask.Code, wTask.Body.String())
	}

	// Cross-tenant isolation: userB must get 404/non-zero code
	wCross := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/skin-analyses/"+analysisID, "", userB)
	var body struct {
		Code int `json:"code"`
	}
	if err := json.Unmarshal(wCross.Body.Bytes(), &body); err != nil || body.Code == 0 {
		t.Fatalf("expected non-zero error code for cross-tenant read, got %s", wCross.Body.String())
	}
}
