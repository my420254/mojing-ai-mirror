package media

import (
	"context"
	"testing"
)

func TestSignedTOSObjectKey(t *testing.T) {
	cases := map[string]string{
		"https://b.tos-cn-beijing.volces.com/skin/a.jpg?X-Tos-Algorithm=x&X-Tos-Signature=y": "skin/a.jpg",
		"https://b.tos-cn-beijing.volces.com/skin/a.jpg?X-Tos-Algorithm=x":                   "",
		"https://cdn.example/skin/a.jpg":                                                     "",
		"/skin/a.jpg?X-Tos-Algorithm=x&X-Tos-Signature=y":                                    "",
		" ":    "",
		"42":   "",
		"::%%": "",
	}
	for raw, want := range cases {
		if got := signedTOSObjectKey(raw); got != want {
			t.Errorf("%q: got %q, want %q", raw, got, want)
		}
	}
}

func TestRewriteWithoutDBKeepsRaw(t *testing.T) {
	urls := []string{"https://b.example/k.jpg?X-Tos-Algorithm=x&X-Tos-Signature=y"}
	NewStable(nil).Rewrite(context.Background(), "u", urls)
	if urls[0] != "https://b.example/k.jpg?X-Tos-Algorithm=x&X-Tos-Signature=y" {
		t.Fatalf("got %q", urls[0])
	}
}
