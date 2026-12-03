package auth_test

import (
	"net/http"
	"testing"

	"github.com/gin-gonic/gin"

	"mojing-backend/internal/auth"
	"mojing-backend/internal/config"
	"mojing-backend/internal/media"
	"mojing-backend/internal/pgtest"
)

func TestAuthRealPGContract(t *testing.T) {
	pool := pgtest.OpenPool(t)
	uid := pgtest.SeedUser(t, pool)

	r := pgtest.NewRouter(uid, func(api *gin.RouterGroup) {
		authn := auth.NewAuthenticator(pool, config.Auth{}, media.NewHandler(pool, config.Config{}))
		authn.RegisterProtected(api)
	})

	// 1. Anonymous user gets 401
	wAnon := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/auth/me", "", "ANONYMOUS")
	if wAnon.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 for anonymous, got %d body=%s", wAnon.Code, wAnon.Body.String())
	}

	// 2. Authenticated seeded user gets 200 profile
	wMe := pgtest.DoJSON(r, http.MethodGet, "/api/mojing/auth/me", "", uid)
	if wMe.Code != http.StatusOK {
		t.Fatalf("expected 200 for /auth/me, got %d body=%s", wMe.Code, wMe.Body.String())
	}
}
