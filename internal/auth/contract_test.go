package auth_test

import (
	"testing"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/contract"
	"mojing-backend/internal/media"
)

func TestMatchesRecording(t *testing.T) {
	contract.ReplayRoutes(t, contract.Auth, func(r contract.Routes) {
		authn := auth.NewAuthenticator(r.DB, config.Auth{}, media.NewHandler(r.DB, config.Config{}))
		authn.RegisterPublic(r.Public)
		authn.RegisterProtected(r.Authed)
	})
}
