package auth

import (
	"context"
	"testing"

	"mojing-backend/internal/config"
)

func TestHashSecretMatchesHotGo(t *testing.T) {
	// sha256("abc"), the value HotGo shared.HashSecret stores for token "abc".
	const want = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
	if got := HashSecret("abc"); got != want {
		t.Fatalf("HashSecret = %s", got)
	}
}

func TestAuthenticateRejectsMissingTokenWithoutDB(t *testing.T) {
	a := NewAuthenticator(nil, config.Auth{}, nil)
	for _, header := range []string{"", "Basic abc", "Bearer "} {
		if _, err := a.Authenticate(context.Background(), header); err == nil || err.Error() != "AUTH_TOKEN_REQUIRED" {
			t.Fatalf("header %q: err = %v", header, err)
		}
	}
}
