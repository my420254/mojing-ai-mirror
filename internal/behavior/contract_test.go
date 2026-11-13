package behavior_test

import (
	"testing"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/behavior"
	"mojing-backend/internal/config"
	"mojing-backend/internal/contract"
	"mojing-backend/internal/httpx"
)

func TestMatchesRecording(t *testing.T) {
	contract.ReplayRoutes(t, contract.Behavior, func(r contract.Routes) {
		group := r.API.Group("", auth.NewAuthenticator(r.DB, config.Auth{}, nil).Require(httpx.AppJSON))
		behavior.Register(group, behavior.NewService(r.DB))
	})
}
