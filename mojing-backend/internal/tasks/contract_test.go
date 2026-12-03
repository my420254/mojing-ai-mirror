package tasks_test

import (
	"log/slog"
	"net/http"
	"testing"
	"time"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/pgtest"
	"mojing-backend/internal/push"
	"mojing-backend/internal/tasks"
)

func TestTasksRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	uid := pgtest.SeedUser(t, pool)
	loc, err := time.LoadLocation("Asia/Shanghai")
	if err != nil {
		t.Fatal(err)
	}

	r := pgtest.NewRouter(uid, func(api *gin.RouterGroup) {
		tasks.New(pool, agent.NewClient("http://127.0.0.1:1", "tok"), &push.LogPublisher{}, loc, slog.New(slog.DiscardHandler)).Register(api)
	})

	w := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/tasks/nonexistent-task", "", uid)
	if w.Code != http.StatusOK && w.Code != http.StatusNotFound {
		t.Fatalf("unexpected status %d body=%s", w.Code, w.Body.String())
	}
}
