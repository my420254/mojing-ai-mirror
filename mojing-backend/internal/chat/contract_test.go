package chat_test

import (
	"encoding/json"
	"log/slog"
	"net/http"
	"testing"
	"time"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/agent"
	"mojing-backend/internal/chat"
	"mojing-backend/internal/config"
	"mojing-backend/internal/device"
	"mojing-backend/internal/media"
	"mojing-backend/internal/pgtest"
	"mojing-backend/internal/push"
)

func TestChatRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	userA := pgtest.SeedUser(t, pool)
	userB := pgtest.SeedUser(t, pool)

	r := pgtest.NewRouter(userA, func(api *gin.RouterGroup) {
		chat.New(
			pool,
			device.NewHandler(pool),
			media.NewHandler(pool, config.Config{}),
			agent.NewIngressClient("http://127.0.0.1:1", time.Second),
			&push.LogPublisher{},
			slog.New(slog.DiscardHandler),
		).Register(api)
	})

	// 1. Create session for userA
	wCreate := pgtest.DoJSON(r, http.MethodPost, "/api/mojing/chat/sessions", `{"title":"PG契约会话"}`, userA)
	if wCreate.Code != http.StatusOK {
		t.Fatalf("create session failed: %d %s", wCreate.Code, wCreate.Body.String())
	}
	var created struct {
		Code int `json:"code"`
		Data struct {
			Session struct {
				SessionID string `json:"session_id"`
			} `json:"session"`
		} `json:"data"`
	}
	if err := json.Unmarshal(wCreate.Body.Bytes(), &created); err != nil || created.Code != 0 || created.Data.Session.SessionID == "" {
		t.Fatalf("unexpected create response: %s", wCreate.Body.String())
	}
	sid := created.Data.Session.SessionID

	// 2. UserB cannot read or delete userA's session
	wCross := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/chat/sessions/"+sid+"/messages", "", userB)
	if wCross.Code == http.StatusOK && !jsonContainsNonZeroCode(wCross.Body.Bytes()) {
		t.Fatalf("cross-tenant read succeeded unexpectedly: %s", wCross.Body.String())
	}

	// 3. UserA lists & deletes session
	wList := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/chat/sessions", "", userA)
	if wList.Code != http.StatusOK {
		t.Fatalf("list failed: %d %s", wList.Code, wList.Body.String())
	}
	wDel := pgtest.DoJSON(r, http.MethodDelete, "/api/mojing/chat/sessions/"+sid, "", userA)
	if wDel.Code != http.StatusOK {
		t.Fatalf("delete failed: %d %s", wDel.Code, wDel.Body.String())
	}
}

func jsonContainsNonZeroCode(raw []byte) bool {
	var body struct {
		Code int `json:"code"`
	}
	return json.Unmarshal(raw, &body) == nil && body.Code != 0
}
