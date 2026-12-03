package skindiary_test

import (
	"encoding/json"
	"net/http"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/media"
	"mojing-backend/internal/pgtest"
	"mojing-backend/internal/skindiary"
)

func TestSkinDiaryRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	userA := pgtest.SeedUser(t, pool)
	userB := pgtest.SeedUser(t, pool)
	diaryID := "sd_" + pgtest.NewUUID()
	taskID := "task_" + pgtest.NewUUID()
	t.Cleanup(func() {
		_, _ = pool.Exec(t.Context(), `DELETE FROM backend.skin_diaries WHERE diary_id = $1`, diaryID)
	})

	if _, err := pool.Exec(t.Context(), `
		INSERT INTO backend.skin_diaries (
			diary_id, user_id, task_id, session_id, message_id, diary_date, summary, payload_json, deleted
		) VALUES (
			$1, $2::uuid, $3, 'sess-1', 'msg-1', '2026-12-03', '温和保湿方案',
			'{"diaryId":"`+diaryID+`","summary":"温和保湿方案","contentDate":"2026-12-03"}'::jsonb,
			FALSE
		)
	`, diaryID, userA, taskID); err != nil {
		t.Fatalf("seed skin_diary: %v", err)
	}

	r := pgtest.NewRouter(userA, func(api *gin.RouterGroup) {
		skindiary.New(nil, media.NewStable(pool)).WithStore(pool).Register(api)
	})

	wHist := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/skin-diaries/history?pageNo=1&pageSize=10", "", userA)
	if wHist.Code != http.StatusOK {
		t.Fatalf("history status=%d body=%s", wHist.Code, wHist.Body.String())
	}
	wDetail := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/skin-diaries/"+diaryID, "", userA)
	if wDetail.Code != http.StatusOK {
		t.Fatalf("detail status=%d body=%s", wDetail.Code, wDetail.Body.String())
	}
	wCross := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/skin-diaries/"+diaryID, "", userB)
	var body struct {
		Code int `json:"code"`
	}
	if err := json.Unmarshal(wCross.Body.Bytes(), &body); err != nil || body.Code == 0 {
		t.Fatalf("expected non-zero error code for cross-tenant read, got %s", wCross.Body.String())
	}
}
